"""OpenCode's `execute` tool stays denied for every worker (templates/opencode).

Shell restrictions alone do not cover a separate JavaScript execution tool.
"""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TEMPLATES = REPO / "templates" / "opencode"
sys.path.insert(0, str(REPO / "scripts"))

import adopt  # noqa: E402
import workflow_config  # noqa: E402


class ExecuteToolDenied(unittest.TestCase):
    def test_project_config_denies_execute(self) -> None:
        config = json.loads((TEMPLATES / "opencode.json").read_text(encoding="utf-8"))
        self.assertEqual(config["permission"].get("execute"), "deny")

    def test_every_agent_denies_execute(self) -> None:
        agents = sorted((TEMPLATES / "agents").glob("*.md"))
        self.assertTrue(agents)
        for agent in agents:
            with self.subTest(agent=agent.name):
                text = agent.read_text(encoding="utf-8")
                front = text.split("---", 2)[1]
                self.assertRegex(front, re.compile(r"^  execute: deny$", re.M))

    def test_read_only_roles_deny_shell_redirection(self) -> None:
        # "git show*": allow also matched `git show X > file`, so a review
        # with `edit: deny` could still write files. The last rule wins.
        for name in ("review.md", "scout.md", "grunt.md"):
            with self.subTest(agent=name):
                front = (TEMPLATES / "agents" / name).read_text(
                    encoding="utf-8").split("---", 2)[1]
                bash = front.split("  bash:\n", 1)[1].split("\n")
                rules = [line for line in bash if line.startswith("    ")]
                self.assertEqual(rules[-1].strip(), '"*>*": deny')


class RenderedAgents(unittest.TestCase):
    """What adopt.py writes from the templates keeps every rule above."""

    def test_no_gate_placeholder_is_left_in_a_rule(self) -> None:
        import dataclasses

        cfg = workflow_config.load_file(REPO / "examples" / "godot.toml")
        gate = workflow_config.Gate(name="g", run="{python} tools/gates.py parse {files}")
        cfg = dataclasses.replace(cfg, gates=(gate,))
        self.assertEqual(adopt.gate_prefixes(cfg), ["python tools/gates.py parse *"])

    def test_no_free_model_is_configured_by_default(self) -> None:
        # Free models may train on prompts; a project's owner decides that first.
        config = json.loads((TEMPLATES / "opencode.json").read_text(encoding="utf-8"))
        self.assertNotIn("-free", config["small_model"])

    def rendered(self, example: str) -> dict[str, str]:
        file = REPO / "examples" / f"{example}.toml"
        cfg = workflow_config.load_file(file)
        return {
            Path(rel).name: text for rel, text in adopt.agent_files(cfg)
        }

    def test_no_placeholder_is_left_and_execute_is_denied_everywhere(self) -> None:
        for example in ("godot", "crpg"):
            for name, text in self.rendered(example).items():
                with self.subTest(example=example, file=name):
                    self.assertNotRegex(text, r"\{[a-z_]+\}")
                    if name.endswith(".md"):
                        front = text.split("---", 2)[1]
                        self.assertRegex(front, re.compile(r"^  execute: deny$", re.M))
                    else:
                        self.assertEqual(json.loads(text)["permission"]["execute"], "deny")

    def test_read_only_roles_still_end_with_the_redirection_deny(self) -> None:
        for name, text in self.rendered("godot").items():
            if not name.endswith(("review.md", "scout.md", "grunt.md")):
                continue
            with self.subTest(file=name):
                bash = text.split("---", 2)[1].split("  bash:\n", 1)[1].split("\n")
                rules = [line for line in bash if line.startswith("    ")]
                self.assertEqual(rules[-1].strip(), '"*>*": deny')

    def test_review_may_run_the_projects_gate_commands_and_nothing_else_but_git_reads(self) -> None:
        text = self.rendered("godot")["samplegame-review.md"]
        bash = text.split("---", 2)[1].split("  bash:\n", 1)[1]
        self.assertIn('"*": deny', bash)
        cfg = workflow_config.load_file(REPO / "examples" / "godot.toml")
        self.assertTrue(cfg.gates)
        for gate in cfg.gates:
            pattern = re.sub(r"\{(unit|files|file)\}", "*", gate.run.strip())
            self.assertIn(f"{json.dumps(pattern)}: allow", bash)
        self.assertNotIn("cargo", bash)

    def test_workers_that_run_commands_cannot_push_or_reach_the_web(self) -> None:
        for name in ("samplegame-implement.md", "samplegame-tests.md"):
            text = self.rendered("godot")[name]
            for rule in ('"git push*": deny', '"curl *": deny', "webfetch: deny", "websearch: deny",
                         '"*.env": deny' if name.endswith("tests.md") else "external_directory: deny"):
                with self.subTest(file=name, rule=rule):
                    self.assertIn(rule, text)

    def test_tests_role_edits_only_the_projects_test_files(self) -> None:
        text = self.rendered("godot")["samplegame-tests.md"]
        edit = text.split("  edit:\n", 1)[1].split("  bash:", 1)[0]
        self.assertIn('"*": deny', edit)
        cfg = workflow_config.load_file(REPO / "examples" / "godot.toml")
        self.assertTrue(cfg.tests.files)
        self.assertIn(f"{json.dumps(cfg.tests.files[0])}: allow", edit)

    def test_templates_name_no_project_language_or_tool(self) -> None:
        for path in sorted(TEMPLATES.rglob("*.*")):
            with self.subTest(file=path.name):
                text = path.read_text(encoding="utf-8").lower()
                for word in ("crpg", "cargo", "rust", "godot"):
                    self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()
