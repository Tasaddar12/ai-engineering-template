"""Exercise the current pinned installer against real disposable repositories."""
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bin/install.py"
PREFIXES = (".github", "agents", "commands", "engineer", "hooks", "scripts", "skills", "bin")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


installer = load("current_installer", ROOT / "bin/install_support.py")
transforms = load("current_export_transforms", ROOT / "bin/export_transforms.py")
posix_shell = load("installer_posix_shell", ROOT / "engineer/bin/lib/posix_shell.py")


def git(directory, *args):
    result = subprocess.run(["git", "-C", str(directory), *args], capture_output=True,
                            text=True, encoding="utf-8", check=True, timeout=30)
    return result.stdout.strip()


class CurrentInstallerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source_temp = tempfile.TemporaryDirectory(prefix="engineer-source-")
        cls.source = Path(cls.source_temp.name).resolve()
        for name in PREFIXES:
            shutil.copytree(ROOT / name, cls.source / name,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        git(cls.source, "init", "-b", "main")
        git(cls.source, "config", "user.name", "Installer Fixture")
        git(cls.source, "config", "user.email", "fixture@example.invalid")
        git(cls.source, "config", "core.autocrlf", "false")
        git(cls.source, "add", *PREFIXES)
        # Windows does not infer this source executable bit from file permissions.
        git(cls.source, "update-index", "--chmod=+x", "engineer/bin/engineer_run")
        git(cls.source, "commit", "-m", "Pinned installer fixture")
        cls.pin = git(cls.source, "rev-parse", "HEAD")

    @classmethod
    def tearDownClass(cls):
        cls.source_temp.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="engineer-target-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        # Dollar signs, apostrophes and whitespace must remain literal shell data.
        self.target = self.base / "project $literal ' quoted"

    def cli(self, *args, expected=0):
        result = subprocess.run([sys.executable, "-I", str(CLI), *map(str, args)],
                                capture_output=True, text=True, encoding="utf-8", timeout=120)
        self.assertEqual(expected, result.returncode, result.stderr[:8000])
        return json.loads(result.stdout if expected == 0 else result.stderr)

    def install(self, host="codex", scope="local", *args, ref=None, expected=0):
        return self.cli("--source", self.source, "--ref", ref or self.pin,
                        "--target", self.target, "--host", host, "--" + scope,
                        *args, expected=expected)

    def apply_plan(self, plan, *args, expected=0, source=None):
        path = self.base / "reviewed-plan.json"
        path.write_text(json.dumps(plan), encoding="utf-8")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        return self.cli("--apply", path, "--reviewed-plan-sha256", digest,
                        "--source", source or self.source, "--target", self.target, *args, expected=expected)

    def snapshot(self):
        if not self.target.exists():
            return {}
        return {path.relative_to(self.target).as_posix():
                (path.read_bytes(), path.stat().st_mtime_ns)
                for path in self.target.rglob("*") if path.is_file()}

    def test_github_templates_install_and_validate_for_both_hosts(self):
        source_forms = ROOT / '.github/ISSUE_TEMPLATE'
        for host in ('codex', 'claude'):
            for scope in ('local', 'global'):
                with self.subTest(host=host, scope=scope):
                    self.target = self.base / (host + '-' + scope)
                    result = self.install(host, scope)
                    self.assertTrue(result['complete'])
                    namespace = self.target / ('.' + host)
                    github = (self.target if scope == 'local' else namespace) / '.github'
                    manifest = json.loads((namespace / 'engineer-install/manifest.json').read_text())
                    for form in source_forms.glob('*.yml'):
                        installed = github / 'ISSUE_TEMPLATE' / form.name
                        self.assertEqual(form.read_bytes(), installed.read_bytes())
                        self.assertEqual('.github/ISSUE_TEMPLATE/' + form.name,
                                         manifest['files'][installed.relative_to(self.target).as_posix()]['source_path'])
                    self.assertFalse((github / 'pull_request_template.md').exists())
                    self.assertFalse(any(entry.get('source_path') == '.github/pull_request_template.md'
                                         for entry in manifest['files'].values()))
                    self.assertEqual({'docs_issue.yml', 'chore.yml', 'feature_request.yml'},
                                     {path.name for path in source_forms.glob('*.yml')}
                                     & {'docs_issue.yml', 'chore.yml', 'feature_request.yml'})
                    for name in ('enhancement', 'feature', 'fix'):
                        relative = '.github/PULL_REQUEST_TEMPLATE/' + name + '.md'
                        installed = github / 'PULL_REQUEST_TEMPLATE' / (name + '.md')
                        self.assertEqual((ROOT / relative).read_bytes(), installed.read_bytes())
                        self.assertEqual(relative, manifest['files'][installed.relative_to(self.target).as_posix()]['source_path'])
                    self.assertEqual(scope == 'local', (self.target / '.github').exists())
                    self.assertFalse((namespace / 'engineer/templates/issue.md').exists())
                    self.assertFalse((namespace / 'engineer/templates/pull-request.md').exists())
                    self.assertFalse((namespace / 'engineer/references/git-workflow.md').exists())
                    # Actual installed runtime consumes the same forms and PR body.
                    driver = '''import re, sys
sys.path.insert(0, sys.argv[1])
from lib import issue_format, delivery
for variant in issue_format.VARIANTS:
    _, body = issue_format.form_body(issue_format.template_path(variant))
    issue_format.validate(body, variant)
body = (issue_format.github_directory() / 'PULL_REQUEST_TEMPLATE/enhancement.md').read_text(encoding='utf-8')
body = re.sub(r'<!--.*?-->', '', body, flags=re.S)
delivery.validate_body(body)
for path in (issue_format.github_directory() / 'PULL_REQUEST_TEMPLATE').glob('*.md'):
    variant_body = re.sub(r'<!--.*?-->', '', path.read_text(encoding='utf-8'), flags=re.S)
    delivery.validate_body(variant_body, path.stem)
try:
    delivery.validate_body(re.sub(r'^## Goal$', '## Removed', body, flags=re.M))
except Exception as exc:
    assert getattr(exc, 'code', None) == 'invalid-pr-body', exc
else:
    raise AssertionError('Missing canonical PR section was accepted')
'''
                    checked = subprocess.run([sys.executable, '-I', '-c', driver, str(namespace / 'engineer/bin')],
                                             cwd=self.target, capture_output=True, text=True, encoding='utf-8')
                    self.assertEqual(0, checked.returncode, checked.stdout + checked.stderr)

    def test_task_scoped_standards_install_for_both_hosts_and_scopes(self):
        roles = ('executor', 'code-reviewer', 'code-fixer', 'planner', 'verifier', 'debugger')
        standards = ROOT / 'engineer/standards'
        for host in ('codex', 'claude'):
            for scope in ('local', 'global'):
                with self.subTest(host=host, scope=scope):
                    self.target = self.base / (host + '-' + scope)
                    self.assertTrue(self.install(host, scope)['complete'])
                    namespace = self.target / ('.' + host)
                    reference_namespace = installer.reference_namespace(host, scope)
                    guide = namespace / 'engineer/references/coding-standards.md'
                    guide_reference = (reference_namespace / 'engineer/references/coding-standards.md').as_posix()
                    installed_standards = namespace / 'engineer/standards'
                    self.assertIn('only the files matching', guide.read_text(encoding='utf-8'))
                    self.assertTrue((guide.parent / '../standards/README.md').is_file())
                    # The installed runtime resolves routing IDs against its own standards copy.
                    pinned = subprocess.run([sys.executable, '-I', str(namespace / 'engineer/bin/engineer.py'), 'query',
                                             'standards-read', 'python.errors.chaining', '--pick', 'documents'],
                                            cwd=self.target, capture_output=True, text=True, encoding='utf-8')
                    self.assertEqual(0, pinned.returncode, pinned.stderr)
                    self.assertEqual('engineer/standards/python/error-handling.md', json.loads(pinned.stdout)[0]['path'])
                    # Curated source text and license notices survive export unchanged.
                    sources = [path for path in standards.rglob('*') if path.is_file()]
                    self.assertTrue(sources)
                    for source in sources:
                        installed = installed_standards / source.relative_to(standards)
                        self.assertEqual(source.read_bytes(), installed.read_bytes(), str(installed))
                    for role in roles:
                        method = namespace / 'agents' / (role + '.md')
                        self.assertIn('@' + guide_reference, method.read_text(encoding='utf-8'))
                        if host == 'codex':
                            native = tomllib.loads(method.with_suffix('.toml').read_text(encoding='utf-8'))
                            method_reference = (reference_namespace / 'agents' / (role + '.md')).as_posix()
                            self.assertIn(method_reference, native['developer_instructions'])
                    for workflow in ('fast', 'execute-phase'):
                        text = (namespace / 'engineer/workflows' / (workflow + '.md')).read_text(encoding='utf-8')
                        self.assertIn('@' + guide_reference, text)
                    # Reference standards do not become callable skills.
                    self.assertFalse(any(installed_standards.rglob('SKILL.md')))
                    skills = self.target / ('.agents/skills' if host == 'codex' else '.claude/skills')
                    self.assertFalse((skills / 'standards').exists())

    def test_claude_install_leaves_model_choice_to_the_orchestrator(self):
        self.install("claude")
        agents = [path for path in (self.target/".claude/agents").glob("*.md") if path.name != "AGENT.md"]
        self.assertGreaterEqual(len(agents), 20)
        for path in agents:
            header = path.read_text(encoding="utf-8").split("---", 2)[1]
            self.assertNotRegex(header, r"(?m)^model\s*:", path.name)
        planner = (self.target/".claude/agents/planner.md").read_text(encoding="utf-8").split("---", 2)[1]
        self.assertRegex(planner, r"(?m)^effort: medium$")

    def test_project_github_templates_preserve_customizations_and_share_hosts(self):
        self.install('codex')
        self.assertTrue(self.install('claude')['complete'])
        form = self.target / '.github/ISSUE_TEMPLATE/bug.yml'
        form.write_text('name: Customized project form\n', encoding='utf-8')
        plan = self.install('claude', 'local', '--dry-run')
        entry = next(e for e in plan['entries'] if e['path'] == '.github/ISSUE_TEMPLATE/bug.yml')
        self.assertEqual('conflict', entry['action'])
        self.assertFalse(plan['complete'])
        self.install('claude')
        self.assertEqual('name: Customized project form\n', form.read_text(encoding='utf-8'))

    def test_github_templates_follow_scope_after_global_local_transition(self):
        for host in ('codex', 'claude'):
            with self.subTest(host=host):
                self.target = self.base / host
                self.assertTrue(self.install(host, 'global')['complete'])
                self.assertTrue(self.install(host, 'local')['complete'])
                namespace = self.target / ('.' + host)
                # Retired global assets remain, but cannot shadow local forms.
                global_form = namespace / '.github/ISSUE_TEMPLATE/bug.yml'
                self.assertTrue(global_form.exists())
                global_form.write_text('name: Damaged retired form\n', encoding='utf-8')
                driver = '''import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from lib import issue_format
assert issue_format.github_directory() == Path.cwd()/'.github'
issue_format.schema()
'''
                checked = subprocess.run([sys.executable, '-I', '-c', driver, str(namespace / 'engineer/bin')],
                                         cwd=self.target, capture_output=True, text=True, encoding='utf-8')
                self.assertEqual(0, checked.returncode, checked.stdout + checked.stderr)
                # Switching back must ignore the retained local project assets.
                global_form.unlink()
                self.assertTrue(self.install(host, 'global')['complete'])
                local_form = self.target / '.github/ISSUE_TEMPLATE/bug.yml'
                local_form.write_text('name: Damaged retired local form\n', encoding='utf-8')
                driver = driver.replace("Path.cwd()/'.github'", "Path(sys.argv[1]).parents[1]/'.github'")
                checked = subprocess.run([sys.executable, '-I', '-c', driver, str(namespace / 'engineer/bin')],
                                         cwd=self.target, capture_output=True, text=True, encoding='utf-8')
                self.assertEqual(0, checked.returncode, checked.stdout + checked.stderr)

    def test_clean_installs_both_hosts_and_scopes_are_noop_on_rerun(self):
        for host in ("codex", "claude"):
            for scope in ("local", "global"):
                with self.subTest(host=host, scope=scope):
                    self.target = self.base / (host + "-" + scope + " $literal ' quoted")
                    preview = self.install(host, scope, "--dry-run")
                    self.assertEqual([], preview["findings"])
                    self.assertTrue(preview["complete"])
                    self.assertFalse(any('/skills/SKILL/' in e['path'] for e in preview['entries']))
                    self.assertFalse(any('/scripts/' in e['path'] for e in preview['entries']))
                    self.assertFalse(self.target.exists())
                    result = self.install(host, scope)
                    self.assertTrue(result["applied"])
                    self.assertTrue(result["complete"])
                    namespace = self.target / ("." + host)
                    self.assertFalse((namespace / "scripts").exists())
                    self.assertFalse(any(path.is_dir() and path.name in {"guides", "maintenance"}
                                         for path in namespace.rglob("*")))
                    entry_name = "AGENTS.md" if host == "codex" else "CLAUDE.md"
                    entry = (namespace if scope == "global" else self.target) / entry_name
                    self.assertIn("ENGINEER MANAGED BEGIN", entry.read_text())
                    self.assertFalse((self.target / ".ai").exists())
                    self.assertFalse((self.target / ".planning").exists())
                    runtime = namespace / "engineer/bin/engineer.py"
                    env = {**os.environ, "ENGINEER_ROOT": str(self.target), "ENGINEER_HOST": host}
                    identity = subprocess.run([sys.executable, "-I", str(runtime), "query", "runtime-identity"],
                                              cwd=self.target, env=env, capture_output=True, text=True, encoding="utf-8", check=True)
                    self.assertEqual("engineer-runtime", json.loads(identity.stdout)["packageName"])
                    self.assertEqual(host, json.loads(identity.stdout)["host"])
                    if host == "codex":
                        config = tomllib.loads((namespace / "config.toml").read_text())
                        self.assertNotIn("skills", config)
                        self.assertTrue((self.target / ".agents/skills/onboard/SKILL.md").is_file())
                        self.assertFalse((namespace / "skills").exists())
                        wrappers = list((namespace / "agents").glob("*.toml"))
                        self.assertEqual(20, len(wrappers))
                        for wrapper in wrappers:
                            role = tomllib.loads(wrapper.read_text(encoding="utf-8"))
                            self.assertEqual(wrapper.stem, role["name"])
                            self.assertTrue(role["description"])
                            self.assertEqual("gpt-6.1-sol", role["model"])
                            self.assertEqual("high", role["model_reasoning_effort"])
                            counterpart = wrapper.with_suffix(".md")
                            instructions = role["developer_instructions"]
                            role_reference = (counterpart.relative_to(self.target).as_posix()
                                              if scope == "local" else "${CODEX_HOME:-$HOME/.codex}/agents/" + counterpart.name)
                            self.assertEqual(
                                "Read and follow the complete role at " + role_reference
                                + " before acting. Read its local workflow and referenced shared rules; "
                                "the assignment bounds your scope. Phase implementation requires the user's "
                                "explicit instruction to implement that phase. "
                                "If that file cannot be read, stop and report the missing counterpart.",
                                instructions)
                            self.assertNotIn('"', instructions)
                            instruction_line = next(line for line in wrapper.read_text(encoding="utf-8").splitlines()
                                                    if line.startswith("developer_instructions = "))
                            self.assertNotIn('\\"', instruction_line)
                            self.assertIn("stop and report", role["developer_instructions"])
                            self.assertNotIn("<role>", role["developer_instructions"])
                            self.assertIn("<role>", counterpart.read_text(encoding="utf-8"))
                            self.assertLess(len(role["developer_instructions"]), 700)
                    else:
                        self.assertTrue((namespace / "skills/onboard/SKILL.md").is_file())
                        self.assertFalse((self.target / ".agents").exists())
                        settings = json.loads((namespace / "settings.json").read_text())
                        self.assertEqual(1, len(settings["hooks"]["PreToolUse"]))
                    before = self.snapshot()
                    rerun_preview = self.install(host, scope, "--dry-run")
                    self.assertTrue(all(e["action"] == "unchanged" for e in rerun_preview["entries"]))
                    rerun = self.install(host, scope)
                    self.assertTrue(rerun["no_op"])
                    self.assertEqual([], rerun["files"])
                    self.assertEqual(before, self.snapshot())

    def test_local_codex_role_references_survive_project_relocation(self):
        self.install()
        original_target = self.target
        relocated = self.base / "relocated checkout with spaces"
        original_target.rename(relocated)
        self.assertFalse(original_target.exists())
        wrappers = list((relocated / ".codex/agents").glob("*.toml"))
        self.assertEqual(20, len(wrappers))
        for wrapper in wrappers:
            with self.subTest(role=wrapper.stem):
                raw = wrapper.read_text(encoding="utf-8")
                instructions = tomllib.loads(raw)["developer_instructions"]
                prefix = "Read and follow the complete role at "
                reference = instructions.removeprefix(prefix).split(" before acting.", 1)[0]
                self.assertEqual(f".codex/agents/{wrapper.stem}.md", reference)
                self.assertNotIn('\\"', raw)
                self.assertNotIn(str(original_target), instructions)
                self.assertFalse(Path(reference).is_absolute())
                self.assertEqual(wrapper.with_suffix(".md"), relocated / reference)
                self.assertIn("<role>", (relocated / reference).read_text(encoding="utf-8"))

    def test_exported_references_do_not_depend_on_install_target(self):
        for host in ("codex", "claude"):
            for scope in ("local", "global"):
                with self.subTest(host=host, scope=scope):
                    first = installer.exports(self.source, self.pin, self.target, host, scope)["payload"]
                    other = self.base / ".worktrees/unrelated checkout"
                    second = installer.exports(self.source, self.pin, other, host, scope)["payload"]
                    self.assertEqual(first, second)
                    for name, (data, _) in first.items():
                        for absolute in (self.target, other, Path(sys.executable)):
                            for spelling in (str(absolute), absolute.as_posix()):
                                self.assertNotIn(spelling.encode(), data, name)

    def test_migration_references_remain_portable(self):
        legacy = self.target / ".ai/commands/custom.md"
        legacy.parent.mkdir(parents=True)
        legacy.write_text("Read .ai/references/custom.md and .ai/runtime/engineer.py.\n", newline="\n")
        for scope in ("local", "global"):
            with self.subTest(scope=scope):
                plan = installer.migration_plan(self.source, self.pin, self.target, "codex", scope)
                entry = next(e for e in plan["entries"] if e.get("legacy_path") == ".ai/commands/custom.md")
                content = base64.b64decode(entry["content"]).decode()
                prefix = ".codex" if scope == "local" else "${CODEX_HOME:-$HOME/.codex}"
                self.assertEqual(f"Read {prefix}/engineer/references/custom.md and "
                                 f"{prefix}/engineer/bin/engineer.py.\n", content)
                self.assertNotIn(str(self.target), content)

    def test_global_migration_refuses_unknown_path_consumers(self):
        legacy = self.target / ".ai/commands/custom.py"
        legacy.parent.mkdir(parents=True)
        legacy.write_text("open('.ai/references/custom.md')\n", newline="\n")
        plan = installer.migration_plan(self.source, self.pin, self.target, "codex", "global")
        self.assertIn("global-migration-reference", [f["code"] for f in plan["findings"]])
        self.assertFalse(plan["complete"])
        failure = self.apply_plan(plan, "--select", ".codex/commands/custom.py", expected=2)
        self.assertEqual("export-blocked", failure["error"])
        self.assertFalse((self.target / ".codex/commands/custom.py").exists())
        self.assertEqual("open('.ai/references/custom.md')\n", legacy.read_text())

    def test_unprefixed_role_references_use_the_installed_host(self):
        source = b"Read ~/.claude/agents/security-auditor.md and @~/.claude/references/rules.md."
        for host in ("codex", "claude"):
            for scope in ("local", "global"):
                ns = installer.reference_namespace(host, scope)
                actual = installer.adapt(source, host, ns, "engineer/workflows/secure-phase.md", []).decode()
                self.assertEqual(f"Read {ns}/agents/security-auditor.md and @{ns}/engineer/references/rules.md.", actual)

    def test_global_bootstrap_and_hook_use_active_host_home(self):
        shell = posix_shell.find_posix_shell("bash")
        if not shell:
            self.skipTest("No POSIX shell is installed")
        for host, variable in (("codex", "CODEX_HOME"), ("claude", "CLAUDE_CONFIG_DIR")):
            with self.subTest(host=host):
                self.target = self.base / (host + " custom home $literal ' quoted")
                self.target.mkdir()
                git(self.target, "init", "-b", "main")
                self.install(host, "global")
                ns = self.target / ("." + host)
                env = {**os.environ, variable: str(ns), "ENGINEER_ROOT": str(self.target), "ENGINEER_HOST": host}
                source = b'_ENGINEER_SHIM_NAME=obsolete\nengineer_run query runtime-identity --pick packageName --raw\n'
                exported = installer.adapt(source, host, installer.reference_namespace(host, "global"),
                                           "engineer/workflows/smoke.sh", []).decode()
                result = subprocess.run([shell, "-c", exported], cwd=self.base, env=env,
                                        capture_output=True, text=True, encoding="utf-8", timeout=30)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual("engineer-runtime", result.stdout.strip())
                settings = (tomllib.loads((ns / "config.toml").read_text()) if host == "codex"
                            else json.loads((ns / "settings.json").read_text()))
                registered = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
                event = {"tool_name": "Write", "cwd": str(self.target),
                         "tool_input": {"file_path": str(self.base / "outside.txt")}}
                result = subprocess.run([shell, "-c", registered], cwd=self.base, env=env,
                                        input=json.dumps(event), capture_output=True, text=True,
                                        encoding="utf-8", timeout=30)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn("Write target is outside", json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"])

    def test_all_persisted_install_files_and_saved_plan_are_portable(self):
        plan_path = self.base / "portable-plan.json"
        self.install("codex", "local", "--plan", plan_path)
        plan = json.loads(plan_path.read_text())
        self.assertEqual(2, plan["schema"])
        self.assertEqual(".", plan["source"])
        self.assertEqual(".", plan["target"])
        self.apply_plan(plan)
        files = [plan_path, *[p for p in self.target.rglob("*") if p.is_file()]]
        self.assertTrue(any(p.name == "identity.json" for p in files))
        self.assertTrue(any(p.name == "journal.json" for p in files))
        self.assertTrue(any(p.name == "reviewed-plan.json" for p in files))
        for path in files:
            data = path.read_bytes()
            for absolute in (self.target, self.source, Path(sys.executable)):
                for spelling in (str(absolute), absolute.as_posix()):
                    self.assertNotIn(spelling.encode(), data, str(path))
                    self.assertNotIn(json.dumps(spelling)[1:-1].encode(), data, str(path))
        manifest = json.loads((self.target / ".codex/engineer-install/manifest.json").read_text())
        self.assertEqual("git-snapshot", manifest["source_kind"])
        self.assertEqual(".", manifest["source"])
        runtime = self.target / ".codex/engineer/bin/engineer.py"
        result = subprocess.run([sys.executable, "-I", str(runtime), "query", "update-context",
                                 "--config-dir", str(self.target / ".codex"), "--runtime", "codex"],
                                capture_output=True, text=True, encoding="utf-8", check=True)
        self.assertEqual("", json.loads(result.stdout)["source_path"])
        result = subprocess.run([sys.executable, "-I", str(runtime), "query", "update.changes",
                                 "--config-dir", str(self.target / ".codex"), "--ref", self.pin],
                                capture_output=True, text=True, encoding="utf-8")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("pinned-update-required", result.stdout + result.stderr)
        self.assertFalse(list(self.target.rglob("__pycache__")))

    def test_portable_plan_requires_explicit_roots_and_rechecks_installation_identity(self):
        plan = self.install("codex", "local", "--dry-run")
        path = self.base / "without-context.json"
        path.write_text(json.dumps(plan))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        failure = self.cli("--apply", path, "--reviewed-plan-sha256", digest, expected=2)
        self.assertEqual("apply-context-required", failure["error"])
        self.assertFalse(self.target.exists())
        identity = self.target / ".codex/engineer-install/identity.json"
        identity.parent.mkdir(parents=True)
        identity.write_text(json.dumps({"schema": 1, "id": "0" * 32}))
        before = self.snapshot()
        failure = self.apply_plan(plan, expected=2)
        self.assertEqual("installation-drift", failure["error"])
        self.assertEqual(before, self.snapshot())

    def test_rollback_uses_relocated_installation_identity(self):
        self.install()
        customized = self.target / ".codex/commands/ship.md"
        customized.write_bytes(b"# Preserve this customized command\n")
        plan = self.install("codex", "local", "--update", "--dry-run")
        entry = next(e for e in plan["entries"] if e["path"] == ".codex/commands/ship.md")
        entry["resolution"] = "backup-and-replace"
        result = self.apply_plan(plan)
        relative_backup = Path(result["backup"]).relative_to(self.target)
        moved = self.base / "moved installation"
        self.target.rename(moved)
        self.target = moved
        result = self.cli("--target", moved, "--host", "codex", "--rollback", moved / relative_backup)
        self.assertTrue(result["rolled_back"])
        self.assertEqual(b"# Preserve this customized command\n", (moved / ".codex/commands/ship.md").read_bytes())
        repeated = self.cli("--target", moved, "--host", "codex", "--rollback", moved / relative_backup)
        self.assertTrue(repeated["rolled_back"])

    def test_rollback_rejects_a_foreign_backup_before_writing(self):
        original = self.install()
        original_backup = Path(original["backup"])
        self.target = self.base / "different installation"
        self.install()
        copied = self.target / ".codex/engineer-install/backups" / original_backup.name
        shutil.copytree(original_backup, copied)
        before = self.snapshot()
        failure = self.cli("--target", self.target, "--host", "codex", "--rollback", copied, expected=2)
        self.assertEqual("rollback-target-mismatch", failure["error"])
        self.assertEqual(before, self.snapshot())

    def test_update_workflow_supplies_portable_plan_roots_and_requires_source(self):
        shell = posix_shell.find_posix_shell("bash")
        if not shell:
            self.skipTest("No POSIX shell is installed")
        self.install()
        runtime = self.target / ".codex/engineer/bin/engineer.py"
        context = subprocess.run([sys.executable, "-I", str(runtime), "query", "update-context",
                                  "--config-dir", str(self.target / ".codex"), "--runtime", "codex"],
                                 capture_output=True, text=True, encoding="utf-8", check=True).stdout
        lines = (ROOT / "engineer/workflows/update.md").read_text(encoding="utf-8").splitlines()
        select_source = next(line for line in lines if line.startswith("UPDATE_SOURCE="))
        require_source = next(line for line in lines if line.startswith(': "${UPDATE_SOURCE:?'))
        apply_line = next(line for line in lines if line.startswith("UPDATE_RESULT="))
        script = ('uc_field() { python -I "$RUNTIME_ENTRY" query json.get --payload "$UC" --field "$1" --raw; }\n'
                  + select_source + "\n" + require_source + "\n")
        env = {**os.environ, "RUNTIME_ENTRY": str(runtime), "UC": context}
        env.pop("UPDATE_SOURCE", None)
        result = subprocess.run([shell, "-c", script], cwd=self.base, env=env,
                                capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("Select the actual local source repository", result.stderr)
        plan = self.install("codex", "local", "--update", "--dry-run")
        path = self.base / "workflow-plan.json"
        path.write_text(json.dumps(plan))
        env.update(UPDATE_SOURCE=str(self.source), UPDATE_TARGET=str(self.target),
                   UPDATER=str(ROOT / "bin/update.py"), UPDATE_PLAN=str(path),
                   REVIEWED_PLAN_SHA256=hashlib.sha256(path.read_bytes()).hexdigest())
        result = subprocess.run([shell, "-c", script + apply_line + '\nprintf "%s" "$UPDATE_RESULT"'],
                                cwd=self.base, env=env, capture_output=True, text=True,
                                encoding="utf-8", timeout=60)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue(json.loads(result.stdout)["no_op"])

    def test_installed_root_pins_cannot_redirect_clone_or_worktree_operations(self):
        shell = posix_shell.find_posix_shell("bash")
        if not shell:
            self.skipTest("No POSIX shell is installed")
        self.install()
        original = self.target
        config = original / ".planning/config.yaml"
        config.parent.mkdir()
        config.write_text("mode: yolo\n", newline="\n")
        git(original, "init", "-b", "main")
        git(original, "config", "user.name", "Portability Fixture")
        git(original, "config", "user.email", "fixture@example.invalid")
        git(original, "config", "core.autocrlf", "false")
        git(original, "add", ".codex", "AGENTS.md", ".planning/config.yaml")
        git(original, "commit", "-m", "Portable project fixture")
        clone, worker = self.base / "cloned project", self.base / "linked worker"
        git(original, "clone", "--quiet", "--no-hardlinks", "--config", "core.autocrlf=false", str(original), str(clone))
        git(original, "worktree", "add", "-b", "portability-worker", str(worker), "HEAD")
        before = config.read_bytes()
        for live in (clone, worker):
            with self.subTest(checkout=live.name):
                live_config = live / ".planning/config.yaml"
                live_config.write_text("mode: interactive\n", newline="\n")
                nested = live / "src/nested"
                nested.mkdir(parents=True)
                scripts = [
                    installer.adapt(b'_ENGINEER_SHIM_NAME=obsolete\nengineer_run query config-get mode --raw\n',
                                    "codex", Path(".codex"), "engineer/workflows/smoke.sh", []).decode(),
                    "python -I " + transforms._quote(".codex/engineer/bin/engineer.py")
                    + " query config-get mode --raw",
                ]
                stale_env = {**os.environ, "ENGINEER_ROOT": str(original), "ENGINEER_HOST": "claude"}
                for script in scripts:
                    for operation in (script, script.replace("config-get mode --raw", "config-set mode interactive")):
                        result = subprocess.run([shell, "-c", operation], cwd=nested, env=stale_env,
                                                capture_output=True, text=True, encoding="utf-8", timeout=30)
                        self.assertNotEqual(0, result.returncode)
                        self.assertIn("root-pin-mismatch", result.stdout + result.stderr)
                        self.assertEqual(before, config.read_bytes())
                        self.assertEqual("mode: interactive\n", live_config.read_text())
                active_env = {**os.environ}
                active_env.pop("ENGINEER_ROOT", None)
                result = subprocess.run([shell, "-c", scripts[0]], cwd=nested, env=active_env,
                                        capture_output=True, text=True, encoding="utf-8", timeout=30)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual("interactive", result.stdout.strip())
                result = subprocess.run([shell, "-c", scripts[1].replace("config-get mode --raw", "config-set mode yolo")],
                                        cwd=nested, env=active_env, capture_output=True, text=True,
                                        encoding="utf-8", timeout=30)
                self.assertEqual(0, result.returncode, result.stderr)
                confirmed = subprocess.run([shell, "-c", scripts[1]], cwd=nested, env=active_env,
                                           capture_output=True, text=True, encoding="utf-8", timeout=30)
                self.assertEqual(0, confirmed.returncode, confirmed.stderr)
                self.assertEqual("yolo", confirmed.stdout.strip())
                self.assertEqual(before, config.read_bytes())
        outside = self.base / "outside checkout"
        outside.mkdir()
        script = "python -I " + transforms._quote(".codex/engineer/bin/engineer.py") + " query config-get mode --raw"
        result = subprocess.run([shell, "-c", script], cwd=outside,
                                env={**os.environ, "ENGINEER_ROOT": str(original)},
                                capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("yolo", result.stdout.strip())

    def test_relocated_old_claude_hook_requires_digest_linked_ownership(self):
        self.install("claude")
        namespace = self.target / ".claude"
        settings_path = namespace / "settings.json"
        old_target = "/old-machine/checkout"
        old_command = shlex.join(["/previous-python/python", "-I",
                                  old_target + "/.claude/hooks/worktree-path-guard.py", "--host", "claude"])
        group = {"matcher": "Agent|Task|Write|Edit|MultiEdit|NotebookEdit|apply_patch",
                 "hooks": [{"type": "command", "command": old_command, "timeout": 10}]}
        owned = json.dumps({"hooks": {"PreToolUse": [group]}}).encode()
        digest = hashlib.sha256(owned).hexdigest()
        manifest_path = namespace / "engineer-install/manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["files"][".claude/settings.json"]["sha256"] = digest
        manifest_path.write_text(json.dumps(manifest))
        snapshot = namespace / "engineer-install/backups/legacy-proof/reviewed-plan.json"
        snapshot.parent.mkdir()
        snapshot.write_text(json.dumps({"schema": 1, "host": "claude", "target": old_target,
                                       "entries": [{"path": ".claude/settings.json", "sha256": digest,
                                                    "content": base64.b64encode(owned).decode()}]}))
        # The original record proves the old command even after a user adds siblings.
        settings_path.write_text(json.dumps({"hooks": {"PreToolUse": [
            {**group, "custom_metadata": "preserve", "hooks": [
                {"type": "command", "command": "keep-user-hook"}, *group["hooks"]]}]}}))
        result = self.install("claude")
        self.assertTrue(result["complete"])
        settings = json.loads(settings_path.read_text())
        hooks = [h["command"] for g in settings["hooks"]["PreToolUse"] for h in g["hooks"]]
        self.assertNotIn(old_command, hooks)
        self.assertIn("keep-user-hook", hooks)
        self.assertEqual("preserve", settings["hooks"]["PreToolUse"][0]["custom_metadata"])
        self.assertEqual(1, hooks.count(installer.hook_command("claude", "local")))

    def test_unproven_absolute_claude_hook_is_preserved_and_blocks_application(self):
        settings_path = self.target / ".claude/settings.json"
        settings_path.parent.mkdir(parents=True)
        command = shlex.join(["/unproven-python", "-I", "/elsewhere/.claude/hooks/worktree-path-guard.py", "--host", "claude"])
        settings_path.write_text(json.dumps({"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": command}]}]}}))
        before = settings_path.read_bytes()
        plan = self.install("claude", "local", "--dry-run")
        self.assertFalse(plan["complete"])
        self.assertIn("legacy-hook-ownership-unresolved", [f["code"] for f in plan["findings"]])
        failure = self.apply_plan(plan, expected=2)
        self.assertEqual("export-blocked", failure["error"])
        self.assertEqual(before, settings_path.read_bytes())

    def test_custom_named_global_namespace_refuses_update_before_default_creation(self):
        for host, variable in (("codex", "CODEX_HOME"), ("claude", "CLAUDE_CONFIG_DIR")):
            with self.subTest(host=host):
                self.target = self.base / (host + " global home")
                self.install(host, "global")
                namespace = self.target / ("." + host)
                runtime = namespace / "engineer/bin/engineer.py"
                env = {**os.environ, variable: str(namespace)}
                result = subprocess.run([sys.executable, "-I", str(runtime), "query", "update-context",
                                         "--config-dir", str(namespace), "--runtime", host],
                                        cwd=self.base, env=env, capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(str(self.target), json.loads(result.stdout)["target"])
                self.assertTrue(self.install(host, "global")["no_op"])
                custom = self.target / "custom-config"
                namespace.rename(custom)
                before = self.snapshot()
                env[variable] = str(custom)
                result = subprocess.run([sys.executable, "-I", str(custom / "engineer/bin/engineer.py"),
                                         "query", "update-context", "--config-dir", str(custom), "--runtime", host],
                                        cwd=self.base, env=env, capture_output=True, text=True, encoding="utf-8")
                self.assertNotEqual(0, result.returncode)
                self.assertIn("unsupported-global-namespace", result.stdout + result.stderr)
                result = subprocess.run([sys.executable, "-I", str(CLI), "--source", str(self.source),
                                         "--ref", self.pin, "--target", str(self.target), "--host", host,
                                         "--global", "--update", "--dry-run"], cwd=self.base, env=env,
                                        capture_output=True, text=True, encoding="utf-8")
                self.assertNotEqual(0, result.returncode)
                self.assertIn("unsupported-global-namespace", result.stdout + result.stderr)
                self.assertFalse(namespace.exists())
                self.assertEqual(before, self.snapshot())

    def test_retired_directories_are_excluded_even_from_older_sources(self):
        source = self.base / "legacy-source"
        git(self.source, "clone", "--quiet", "--no-hardlinks", str(self.source), str(source))
        git(source, "config", "user.name", "Installer Fixture")
        git(source, "config", "user.email", "fixture@example.invalid")
        retired = ("guides", "maintenance", "engineer/guides", "engineer/maintenance",
                   "bin/guides", "bin/maintenance")
        for directory in retired:
            path = source / directory / "legacy.md"
            path.parent.mkdir(parents=True)
            path.write_text("Retired authoring material must never be installed.\n", encoding="utf-8")
        git(source, "add", *retired)
        git(source, "commit", "-m", "Legacy source with retired folders")
        pin = git(source, "rev-parse", "HEAD")
        for host in ("codex", "claude"):
            for scope in ("local", "global"):
                with self.subTest(host=host, scope=scope):
                    payload = installer.exports(source, pin, self.target, host, scope)["payload"]
                    self.assertFalse(any({"guides", "maintenance"} & set(Path(name).parts[:-1])
                                         for name in payload))
                    self.assertIn("." + host + "/engineer/bin/engineer.py", payload)

    def test_install_preserves_project_instructions_settings_and_planning(self):
        for host in ("codex", "claude"):
            with self.subTest(host=host):
                self.target = self.base / host
                namespace = self.target / ("." + host)
                namespace.mkdir(parents=True)
                entry = self.target / ("AGENTS.md" if host == "codex" else "CLAUDE.md")
                entry.write_bytes(b"# Customer instructions\r\nPreserve billing invariants.\r\n")
                planning = self.target / ".planning/PROJECT.md"
                planning.parent.mkdir()
                planning.write_bytes(b"# Approved customer scope\r\n")
                if host == "codex":
                    config_path = namespace / "config.toml"
                    config_path.write_text('model = "keep-model"\n[agents]\nmax_threads = 3\n')
                else:
                    config_path = namespace / "settings.json"
                    config_path.write_text(json.dumps({"env": {"KEEP": "yes"}, "hooks": {"PreToolUse": [
                        {"matcher": "Read", "hooks": [{"type": "command", "command": "keep-hook"}]}]}}))
                self.install(host)
                self.assertTrue(entry.read_bytes().startswith(b"# Customer instructions\r\n"))
                self.assertEqual(b"# Approved customer scope\r\n", planning.read_bytes())
                config = (tomllib.loads(config_path.read_text()) if host == "codex"
                          else json.loads(config_path.read_text()))
                if host == "codex":
                    self.assertEqual("keep-model", config["model"])
                    self.assertEqual(3, config["agents"]["max_threads"])
                else:
                    self.assertEqual("yes", config["env"]["KEEP"])
                    self.assertEqual("keep-hook", config["hooks"]["PreToolUse"][0]["hooks"][0]["command"])

    def test_conflicts_are_incomplete_preserved_and_explicit_replacement_is_backed_up(self):
        self.install()
        customized = self.target / ".codex/commands/ship.md"
        customized.write_bytes(b"# Customer shipping process\n")
        preview = self.install("codex", "local", "--update", "--dry-run")
        self.assertFalse(preview["complete"])
        entry = next(e for e in preview["entries"] if e["path"] == ".codex/commands/ship.md")
        self.assertEqual("conflict", entry["action"])
        result = self.apply_plan(preview)
        self.assertFalse(result["complete"])
        self.assertEqual(b"# Customer shipping process\n", customized.read_bytes())
        preview = self.install("codex", "local", "--update", "--dry-run")
        entry = next(e for e in preview["entries"] if e["path"] == ".codex/commands/ship.md")
        entry["resolution"] = "backup-and-replace"
        result = self.apply_plan(preview, "--select", entry["path"])
        self.assertTrue(result["complete"])
        journal = json.loads((Path(result["backup"]) / "journal.json").read_text())
        change = next(e for e in journal["changes"] if e["path"] == entry["path"])
        self.assertEqual(b"# Customer shipping process\n", (Path(result["backup"]) / change["backup"]).read_bytes())

    def legacy_codex_skills(self):
        self.install()
        shutil.move(self.target / ".agents/skills", self.target / ".codex/skills")
        manifest_path = self.target / ".codex/engineer-install/manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["files"] = {name.replace(".agents/skills/", ".codex/skills/", 1): value
                             for name, value in manifest["files"].items()}
        manifest_path.write_text(json.dumps(manifest))
        config_path = self.target / ".codex/config.toml"
        config = config_path.read_text().replace(installer.END,
            '[[skills.config]]\npath = "skills/onboard/SKILL.md"\nenabled = true\n' + installer.END)
        config_path.write_text(config)
        return manifest_path

    def test_codex_role_skill_query_reads_discoverable_project_skills(self):
        self.install()
        role = self.target / ".codex/agents/executor.md"
        role.write_text(role.read_text(encoding="utf-8").replace(
            "name: executor", "name: executor\nskills: onboard", 1), encoding="utf-8")
        runtime = self.target / ".codex/engineer/bin/engineer.py"
        result = subprocess.run([sys.executable, "-I", str(runtime), "query", "agent-skills",
                                 "executor", "--skills-only"], cwd=self.target,
                                env={**os.environ, "ENGINEER_ROOT": str(self.target), "ENGINEER_HOST": "codex"},
                                capture_output=True, text=True, encoding="utf-8", check=True)
        expected = (self.target / ".agents/skills/onboard/SKILL.md").read_text(encoding="utf-8")
        self.assertIn(expected, json.loads(result.stdout))

    def test_codex_skill_upgrade_retires_only_managed_registration_and_rolls_back(self):
        self.legacy_codex_skills()
        legacy = self.target / ".codex/skills/onboard/SKILL.md"
        original = legacy.read_bytes()
        config_path = self.target / ".codex/config.toml"
        config_path.write_text('[[skills.config]]\npath = "my-custom/SKILL.md"\nenabled = false\n'
                               + config_path.read_text())
        old_config = config_path.read_bytes()
        preview = self.install("codex", "local", "--update", "--dry-run")
        self.assertTrue(preview["complete"])
        self.assertIn(".codex/skills/onboard/SKILL.md", preview["retired_preserved"])
        result = self.apply_plan(preview)
        self.assertTrue(result["complete"])
        self.assertEqual(original, legacy.read_bytes())
        self.assertTrue((self.target / ".agents/skills/onboard/SKILL.md").is_file())
        self.assertEqual([{"path": "my-custom/SKILL.md", "enabled": False}],
                         tomllib.loads(config_path.read_text())["skills"]["config"])
        self.cli("--target", self.target, "--host", "codex", "--rollback", result["backup"])
        self.assertEqual(old_config, config_path.read_bytes())
        self.assertFalse((self.target / ".agents/skills/onboard/SKILL.md").exists())
        self.assertEqual(original, legacy.read_bytes())

    def test_customized_legacy_skill_requires_review_and_keeps_original_backup(self):
        self.legacy_codex_skills()
        legacy = self.target / ".codex/skills/onboard/SKILL.md"
        custom = b"# Customer onboarding customizations\n"
        legacy.write_bytes(custom)
        name = ".agents/skills/onboard/SKILL.md"
        preview = self.install("codex", "local", "--update", "--dry-run")
        entry = next(e for e in preview["entries"] if e["path"] == name)
        self.assertEqual("conflict", entry["action"])
        result = self.apply_plan(preview)
        self.assertFalse(result["complete"])
        self.assertFalse((self.target / name).exists())
        self.assertEqual(custom, legacy.read_bytes())
        preview = self.install("codex", "local", "--update", "--dry-run")
        entry = next(e for e in preview["entries"] if e["path"] == name)
        entry["resolution"] = "backup-and-replace"
        result = self.apply_plan(preview, "--select", name)
        self.assertTrue(result["complete"])
        journal = json.loads((Path(result["backup"]) / "journal.json").read_text())
        self.assertEqual(custom, (Path(result["backup"]) / journal["legacy_backups"][0]["backup"]).read_bytes())
        self.assertEqual(custom, legacy.read_bytes())
        rerun = self.install("codex", "local", "--update", "--dry-run")
        self.assertTrue(rerun["complete"])
        self.assertTrue(all(e["action"] == "unchanged" for e in rerun["entries"]))

    def test_additional_legacy_skill_migrates_with_assets_and_stale_source_refuses(self):
        self.legacy_codex_skills()
        extra = self.target / ".codex/skills/customer"
        extra.mkdir()
        (extra / "SKILL.md").write_bytes(b"# Customer skill\n")
        (extra / "asset.txt").write_bytes(b"original bytes\n")
        update = self.install("codex", "local", "--update", "--dry-run")
        self.assertIn("codex-skill-migration-required", [f["code"] for f in update["findings"]])
        self.assertEqual("export-blocked", self.apply_plan(update, expected=2)["error"])
        migration = self.install("codex", "local", "--migrate-existing", "--dry-run")
        self.assertTrue(migration["complete"])
        (extra / "asset.txt").write_bytes(b"changed after preview\n")
        self.assertEqual("plan-drift", self.apply_plan(migration, "--select", ".agents/skills/customer/asset.txt", expected=2)["error"])
        migration = self.install("codex", "local", "--migrate-existing", "--dry-run")
        selections = [arg for name in sorted({e["path"] for e in migration["entries"]})
                      for arg in ("--select", name)]
        result = self.apply_plan(migration, *selections)
        self.assertTrue(result["complete"])
        for name in ("SKILL.md", "asset.txt"):
            self.assertEqual((extra / name).read_bytes(),
                             (self.target / ".agents/skills/customer" / name).read_bytes())
        update = self.install("codex", "local", "--update", "--dry-run")
        self.assertTrue(update["complete"])
        self.assertEqual([], update["findings"])
        self.cli("--target", self.target, "--host", "codex", "--rollback", result["backup"])
        self.assertFalse((self.target / ".agents/skills/customer/SKILL.md").exists())
        self.assertTrue((extra / "SKILL.md").is_file())

    def test_update_pins_revision_and_rollback_restores_previous_bytes(self):
        self.install()
        before = (self.target / ".codex/commands/ship.md").read_bytes()
        updated = self.source / "commands/ship.md"
        original = updated.read_bytes()
        try:
            updated.write_bytes(original + b"\n<!-- fixture update -->\n")
            git(self.source, "add", "commands/ship.md")
            git(self.source, "commit", "-m", "New pinned fixture revision")
            revision = git(self.source, "rev-parse", "HEAD")
            preview = self.install("codex", "local", "--update", "--dry-run", ref=revision)
            self.assertEqual(revision, preview["revision"])
            self.assertTrue(preview["complete"])
            applied = self.apply_plan(preview)
            self.assertIn(b"fixture update", (self.target / ".codex/commands/ship.md").read_bytes())
            self.cli("--target", self.target, "--host", "codex", "--rollback", applied["backup"])
            self.assertEqual(before, (self.target / ".codex/commands/ship.md").read_bytes())
            manifest = json.loads((self.target / ".codex/engineer-install/manifest.json").read_text())
            self.assertEqual(self.pin, manifest["revision"])
        finally:
            updated.write_bytes(original)

    def test_unknown_javascript_still_refuses_before_any_install_write(self):
        content = b'```bash\nnode -e \'require("unknown-runtime").mutate()\'\n```\n'
        source = self.base / "unsupported-source"
        (source / "engineer/bin").mkdir(parents=True)
        (source / "commands").mkdir()
        (source / "engineer/bin/engineer.py").write_text("# Populated fixture runtime\n")
        (source / "commands/unknown.md").write_bytes(content)
        git(source, "init", "-b", "main")
        git(source, "config", "user.name", "Installer Fixture")
        git(source, "config", "user.email", "fixture@example.invalid")
        git(source, "add", "engineer", "commands")
        git(source, "commit", "-m", "Unsupported JavaScript fixture")
        failure = self.cli("--source", source, "--ref", "HEAD", "--target", self.target,
                           "--host", "codex", "--local", expected=2)
        self.assertEqual("export-blocked", failure["error"])
        self.assertEqual("unported-runtime-javascript", failure["findings"][0]["code"])
        self.assertFalse(self.target.exists())

    def test_stale_target_and_review_token_fail_without_overwriting_changes(self):
        preview = self.install("codex", "local", "--dry-run")
        custom = self.target / "AGENTS.md"
        custom.parent.mkdir(parents=True)
        custom.write_bytes(b"# New instructions since preview\n")
        failure = self.apply_plan(preview, expected=2)
        self.assertEqual("plan-drift", failure["error"])
        self.assertEqual(b"# New instructions since preview\n", custom.read_bytes())
        path = self.base / "bad-token.json"
        path.write_text(json.dumps(preview))
        failure = self.cli("--apply", path, "--reviewed-plan-sha256", "0" * 64, expected=2)
        self.assertEqual("review-token-mismatch", failure["error"])

    def test_installed_bootstrap_runs_from_project_root_with_relative_path(self):
        shell = posix_shell.find_posix_shell("bash")
        if not shell:
            self.skipTest("No POSIX shell is installed")
        self.install()
        namespace = Path(".codex")
        source = '_ENGINEER_SHIM_NAME="engineer_run"; obsolete bootstrap\nengineer_run query runtime-identity --pick packageName --raw\n'
        exported = installer.adapt(source.encode(), "codex", namespace,
                                   "engineer/workflows/smoke.sh", []).decode()
        env = {**os.environ, "ENGINEER_ROOT": str(self.target), "ENGINEER_HOST": "codex"}
        result = subprocess.run([shell, "-c", exported], cwd=self.target, env=env,
                                capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("engineer-runtime", result.stdout.strip())

    def test_reviewfix_claude_mixed_hook_group_preserves_siblings_and_metadata(self):
        self.install("claude")
        settings_path = self.target / ".claude/settings.json"
        settings = json.loads(settings_path.read_text())
        own = settings["hooks"]["PreToolUse"][0]["hooks"][0]
        legacy = ('"' + sys.executable + '" -I "' + str(self.target / ".claude/hooks/worktree-path-guard.py")
                  + '" --host claude')
        siblings = [{"type": "command", "command": "keep-first", "timeout": 7},
                    {"type": "command", "command": "keep-last", "timeout": 19}]
        previous = shlex.join(["previous-python-install/python", "-I",
                               (self.target / ".claude/hooks/worktree-path-guard.py").as_posix(),
                               "--host", "claude"])
        original = {"matcher": "Write|Edit", "timeout": 23, "custom_metadata": {"keep": True},
                    "hooks": [siblings[0], own, {**own, "command": legacy},
                              {**own, "command": previous}, siblings[1]]}
        settings["hooks"]["PreToolUse"] = [original]
        settings_path.write_text(json.dumps(settings))
        self.install("claude")
        refreshed = json.loads(settings_path.read_text())["hooks"]["PreToolUse"]
        self.assertEqual({**original, "hooks": siblings}, refreshed[0])
        managed = [hook for group in refreshed for hook in group["hooks"]
                   if hook.get("command") in (own["command"], legacy)]
        self.assertEqual([own], managed)
        before = settings_path.read_bytes()
        self.assertTrue(self.install("claude")["no_op"])
        self.assertEqual(before, settings_path.read_bytes())

    def test_reviewfix_registered_hook_executes_literal_paths_and_retains_advice(self):
        shell = posix_shell.find_posix_shell("bash")
        if not shell:
            self.skipTest("No POSIX shell is installed")
        for host in ("codex", "claude"):
            with self.subTest(host=host):
                self.target = self.base / (host + " project $ENGINEER_REVIEW_LITERAL ' $(printf injected)")
                self.target.mkdir()
                git(self.target, "init", "-b", "main")
                self.install(host)
                namespace = self.target / ("." + host)
                settings = (tomllib.loads((namespace / "config.toml").read_text()) if host == "codex"
                            else json.loads((namespace / "settings.json").read_text()))
                registered = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
                payload = {"tool_name": "Write", "cwd": str(self.target),
                           "tool_input": {"file_path": str(self.base / "outside-checkout.txt")}}
                subdirectory = self.target / "src/nested"
                subdirectory.mkdir(parents=True)
                result = subprocess.run([shell, "-c", registered], cwd=subdirectory, input=json.dumps(payload),
                                        env={**os.environ, "ENGINEER_REVIEW_LITERAL": "expanded"},
                                        capture_output=True, text=True, encoding="utf-8", timeout=30)
                self.assertEqual(0, result.returncode, result.stderr)
                advice = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
                self.assertIn("Write target is outside the actual assigned checkout", advice)

    def test_reviewfix_partial_selection_does_not_claim_unowned_identical_exports(self):
        source = self.base / "minimal-source"
        (source / "engineer/bin").mkdir(parents=True)
        (source / "commands").mkdir()
        (source / "engineer/bin/engineer.py").write_text("# Fixture runtime\n")
        (source / "commands/task.md").write_text("# Fixture command\n")
        git(source, "init", "-b", "main")
        git(source, "config", "user.name", "Installer Fixture")
        git(source, "config", "user.email", "fixture@example.invalid")
        git(source, "add", "engineer", "commands")
        git(source, "commit", "-m", "Minimal source ownership fixture")
        exported = installer.exports(source, "HEAD", self.target, "codex", "local", no_hooks=True)
        self.assertEqual(5, len(exported["payload"]))
        for name, (data, mode) in exported["payload"].items():
            installer.atomic(self.target / name, data, mode)
        preview = self.cli("--source", source, "--ref", "HEAD", "--target", self.target,
                           "--host", "codex", "--local", "--no-hooks", "--dry-run")
        self.assertTrue(all(e["action"] == "unchanged" for e in preview["entries"]))
        selected = preview["entries"][0]["path"]
        applied = self.apply_plan(preview, "--select", selected, source=source)
        self.assertFalse(applied["complete"])
        manifest_path = self.target / ".codex/engineer-install/manifest.json"
        manifest = json.loads(manifest_path.read_text())
        self.assertFalse(manifest["complete"])
        self.assertEqual([selected], list(manifest["files"]))
        preview = self.cli("--source", source, "--ref", "HEAD", "--target", self.target,
                           "--host", "codex", "--local", "--no-hooks", "--dry-run")
        self.assertTrue(self.apply_plan(preview, source=source)["complete"])
        self.assertEqual(5, len(json.loads(manifest_path.read_text())["files"]))


class ExportJsonAdapters(unittest.TestCase):
    def execute(self, script, value=None, env=None, arguments=()):
        source = "node -e " + shlex.quote(script)
        converted = transforms._node_calls(source, lambda verb: "unused-runtime " + verb, "workflow.md")
        self.assertNotIn("node -e", converted)
        argv = shlex.split(converted)
        argv[0] = sys.executable
        return subprocess.run([*argv, *arguments], input=json.dumps(value),
                              env={**os.environ, **(env or {})}, capture_output=True,
                              text=True, encoding="utf-8", timeout=10)

    def test_json_adapters_preserve_scope_and_validate_arrays(self):
        script = ('let s="";process.stdin.on("data",d=>s+=d).on("end",()=>{const '
                  'v=JSON.parse(s).files_deleted||[];if(!Array.isArray(v)||v.some(x=>typeof '
                  'x!=="string"))process.exit(1);process.stdout.write(JSON.stringify(v))})')
        for value in ({}, {"files_deleted": None}, {"files_deleted": ["path with spaces", "quote'and$dollar"]}):
            result = self.execute(script, value)
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(value.get("files_deleted") or [], json.loads(result.stdout))
        for value in ({"files_deleted": {}}, {"files_deleted": [42]}, {"files_deleted": "src"}):
            self.assertNotEqual(0, self.execute(script, value).returncode)
        result = self.execute('process.stdout.write(JSON.stringify(process.argv.slice(1)))',
                              arguments=("one value", "two'$") )
        self.assertEqual(["one value", "two'$"], json.loads(result.stdout))
        result = self.execute('process.stdout.write(JSON.stringify([...new Set([process.env.EXPECTED_BASE,process.env.QUICK_PLAN_PARENT].filter(Boolean))]))',
                              env={"EXPECTED_BASE": "same", "QUICK_PLAN_PARENT": "same"})
        self.assertEqual(["same"], json.loads(result.stdout))


if __name__ == "__main__":
    unittest.main()
