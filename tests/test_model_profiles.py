"""The orchestrator, not the agent file, decides which model each role runs on."""
import re
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"engineer/bin"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import models  # noqa: E402
from test_engineer_runtime import RuntimeCase  # noqa: E402

ROLES = sorted(path.stem for path in (ROOT/"agents").glob("*.md") if path.stem != "AGENT")
ROW = re.compile(r"^\| ([a-z-]+) \| (\w+) \| (\w+) \| (\w+) \| (\w+) \| inherit \|$", re.M)


def frontmatter(path):
    return path.read_text(encoding="utf-8").split("---", 2)[1]


class ProfileTable(unittest.TestCase):
    def test_every_role_has_a_profile(self):
        self.assertEqual(ROLES, sorted(models.MODEL_PROFILES))

    def test_reference_table_matches_the_runtime(self):
        text = (ROOT/"engineer/references/model-profiles.md").read_text(encoding="utf-8")
        self.assertEqual(models.MODEL_PROFILES, {row[0]: row[1:] for row in ROW.findall(text)})

    def test_no_agent_file_names_a_model(self):
        self.assertEqual([], [role for role in ROLES
                              if re.search(r"(?m)^model\s*:", frontmatter(ROOT/"agents"/(role+".md")))])


class SpawnsCarryAModel(unittest.TestCase):
    def test_every_agent_call_to_a_known_role_passes_a_model(self):
        missing, checked = [], 0
        for path in sorted((ROOT/"engineer/workflows").rglob("*.md")):
            text = path.read_text(encoding="utf-8")
            for match in re.finditer(r'^\s*subagent_type="([^"]+)",?$', text, re.M):
                if match.group(1) not in ROLES and match.group(1) != "{EXECUTOR_TYPE}":
                    continue
                start = text.rfind("Agent(", 0, match.start())
                checked += 1
                if not re.search(r'\bmodel="\{\w+\}"', text[start:text.index("```", match.end())]):
                    missing.append("%s: %s" % (path.name, match.group(1)))
        self.assertGreaterEqual(checked, 20)
        self.assertEqual([], missing)


class ProfileResolution(RuntimeCase):
    def setUp(self):
        super().setUp()
        self.env["ENGINEER_HOST"] = "claude"

    def model(self, role):
        return self.cli("resolve-model", role, "--raw", raw=True)

    def test_adaptive_routes_every_role(self):
        self.put(".planning/config.yaml", "model_profile: adaptive\n")
        for role in ROLES:
            with self.subTest(role=role):
                self.assertEqual(models.MODEL_PROFILES[role][3], self.model(role))
        self.assertEqual(("opus", "sonnet", "haiku"),
                         tuple(self.model(role) for role in ("planner", "executor", "plan-checker")))
        result = self.cli("resolve-model", "planner")
        self.assertEqual(("profile", False), (result["source"], result["inherit"]))

    def test_workflow_packets_carry_the_profile_models(self):
        self.put(".planning/config.yaml", "model_profile: adaptive\n")
        for kind, field, expected in (("map-codebase", "mapper_model", "haiku"), ("quick", "planner_model", "opus"),
                                      ("quick", "executor_model", "sonnet"), ("quick", "checker_model", "haiku")):
            with self.subTest(kind=kind, field=field):
                self.assertEqual(expected, self.cli("init."+kind, "example")[field])

    def test_specialist_without_a_profile_keeps_its_own_model(self):
        self.put(".claude/agents/specialist.md", "---\nname: specialist\nmodel: opus\n---\n")
        self.assertEqual("inherit", self.model("specialist"))

    def test_other_profiles_and_the_default(self):
        self.assertEqual(("opus", "sonnet"), (self.model("planner"), self.model("executor")))
        for profile, expected in (("quality", "opus"), ("balanced", "sonnet"), ("budget", "haiku"), ("inherit", "inherit")):
            with self.subTest(profile=profile):
                self.put(".planning/config.yaml", "model_profile: %s\n" % profile)
                self.assertEqual(expected, self.model("phase-researcher"))

    def test_project_setting_wins_over_the_profile(self):
        self.put(".planning/config.yaml", "model_profile: adaptive\nagents:\n  executor:\n    model: opus\n"
                                          "  planner:\n    model: inherit\n  verifier:\n    effort: high\n")
        self.assertEqual(("opus", "inherit", "sonnet"),
                         tuple(self.model(role) for role in ("executor", "planner", "verifier")))
        self.assertEqual(("config", "profile"),
                         tuple(self.cli("resolve-model", role)["source"] for role in ("executor", "verifier")))
        self.assertEqual("config", self.cli("resolve-effort", "verifier")["source"])

    def test_unknown_profile_is_refused(self):
        self.put(".planning/config.yaml", "model_profile: turbo\n")
        self.cli("resolve-model", "executor", status=2, raw=True)

    def test_codex_does_not_use_the_claude_table(self):
        self.put(".planning/config.yaml", "model_profile: adaptive\n")
        self.assertEqual("inherit", self.cli("resolve-model", "planner", "--host", "codex", "--raw", raw=True))


if __name__ == "__main__":
    unittest.main()
