#!/usr/bin/env python3
"""Tests for adopt.py: the dry run writes nothing, --write writes everything,
a second run changes nothing, existing files are kept, and a folder that is not
a git repository is refused. Each test runs the script as a command in a
throwaway git repository."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
sys.path.insert(0, str(SCRIPTS))

import workflow_config as wc  # noqa: E402

ADOPT = SCRIPTS / "adopt.py"
NAME = "demo"  # the repository folder is called this, so the project name is too

FILES = [
    "agent-workflow.toml",
    "opencode.json",
    ".opencode/agents/demo-implement.md",
    ".opencode/agents/demo-tests.md",
    ".opencode/agents/demo-review.md",
    ".opencode/agents/demo-scout.md",
    ".opencode/agents/demo-grunt.md",
    "docs/PROJECT_STATE.md",
    "tasks/BACKLOG.md",
    "docs/LESSONS.md",
]


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd, capture_output=True, text=True,
    )


def snapshot(root: Path) -> dict[str, str]:
    """Every file under *root* except .git, with a hash of its content."""
    out = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and ".git" not in path.relative_to(root).parts[:1]:
            out[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


class AdoptCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="adopt ")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / NAME
        self.root.mkdir()
        self.slots = self.tmp / f"{NAME}-slots"

    def repo(self, commit: bool = True) -> None:
        self.assertEqual(git(self.root, "init", "-q").returncode, 0)
        if commit:
            (self.root / "README.md").write_text("hello\n", encoding="utf-8")
            git(self.root, "add", "README.md")
            self.assertEqual(git(self.root, "commit", "-qm", "first").returncode, 0)

    def adopt(self, *args: str, root: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(ADOPT), "--root", str(root or self.root), *args],
            capture_output=True, text=True, timeout=120,
        )

    def commits(self) -> int:
        return len(git(self.root, "rev-list", "--all").stdout.split())


class NotARepository(AdoptCase):
    def test_a_folder_that_is_not_a_repository_is_refused(self) -> None:
        result = self.adopt("--write")
        self.assertEqual(result.returncode, 2)
        self.assertIn("not a git repository", result.stderr)
        self.assertIn("git init", result.stderr)
        self.assertEqual(snapshot(self.root), {})
        self.assertFalse(self.slots.exists())

    def test_a_subfolder_of_a_repository_is_refused(self) -> None:
        self.repo()
        sub = self.root / "inner"
        sub.mkdir()
        result = self.adopt("--write", root=sub)
        self.assertEqual(result.returncode, 2)
        self.assertIn("inside the git repository", result.stderr)
        self.assertEqual(list(sub.iterdir()), [])


class DryRun(AdoptCase):
    def test_dry_run_lists_every_file_and_writes_nothing(self) -> None:
        self.repo()
        before = snapshot(self.root)
        result = self.adopt()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("DRY RUN demo"), result.stdout)
        for rel in FILES + [".gitignore"]:
            self.assertRegex(result.stdout, rf"would (write|append to)\s+{rel}")
        self.assertIn("slot-1", result.stdout)
        self.assertEqual(snapshot(self.root), before)
        self.assertFalse(self.slots.exists())
        self.assertEqual(git(self.root, "worktree", "list").stdout.count("\n"), 1)


class Write(AdoptCase):
    def test_write_creates_everything_and_commits_nothing(self) -> None:
        self.repo()
        result = self.adopt("--write")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("ADOPTED demo"), result.stdout)
        for rel in FILES:
            self.assertTrue((self.root / rel).is_file(), rel)
        cfg = wc.load(self.root)
        self.assertEqual(cfg.name, NAME)
        self.assertEqual(cfg.main_branch, git(self.root, "symbolic-ref", "--short", "HEAD").stdout.strip())
        ignore = (self.root / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("/.agents/", ignore)
        self.assertIn("/BRIEF.md", ignore)
        listed = git(self.root, "worktree", "list").stdout
        for number in (*cfg.slots.build, *cfg.slots.docs):
            slot = self.slots / f"slot-{number}"
            self.assertTrue(slot.is_dir(), slot)
            self.assertTrue(git(slot, "rev-parse", "--git-dir").returncode == 0)
            self.assertIn(slot.name, listed)
        self.assertEqual(self.commits(), 1)
        self.assertIn("never commits", result.stdout)

    def test_agent_files_carry_the_project_name_and_no_other_project(self) -> None:
        self.repo()
        self.adopt("--write")
        for rel in FILES:
            text = (self.root / rel).read_text(encoding="utf-8")
            self.assertNotIn("{name}", text, rel)
            self.assertNotRegex(text, r"\{(date|gate_allows|test_edit_rules|doc_edit_rules|dependency_denies)\}", rel)
            self.assertNotIn("crpg", text.lower(), rel)
        review = (self.root / ".opencode/agents/demo-review.md").read_text(encoding="utf-8")
        self.assertIn("Reviews a demo branch", review)

    def test_kind_starts_from_the_example_with_the_projects_name(self) -> None:
        self.repo()
        result = self.adopt("--write", "--kind", "godot", "--no-slots")
        self.assertEqual(result.returncode, 0, result.stderr)
        cfg = wc.load(self.root)
        self.assertEqual(cfg.name, NAME)
        self.assertEqual(cfg.slots.dir, self.slots.resolve())
        self.assertTrue(cfg.gates)
        review = (self.root / ".opencode/agents/demo-review.md").read_text(encoding="utf-8")
        for gate in cfg.gates:
            first = gate.run.split("{")[0].rstrip()
            self.assertIn(first, review)
        self.assertFalse(self.slots.exists())

    def test_unknown_kind_is_refused_and_names_the_known_ones(self) -> None:
        self.repo()
        result = self.adopt("--write", "--kind", "nonesuch")
        self.assertEqual(result.returncode, 2)
        self.assertIn("godot", result.stderr)
        self.assertEqual(snapshot(self.root), {"README.md": snapshot(self.root)["README.md"]})

    def test_a_repository_with_no_commit_gets_files_but_skips_the_slots(self) -> None:
        self.repo(commit=False)
        result = self.adopt("--write")
        self.assertEqual(result.returncode, 0, result.stderr)
        for rel in FILES:
            self.assertTrue((self.root / rel).is_file(), rel)
        self.assertIn("no commit yet", result.stdout)
        self.assertFalse(self.slots.exists())


class SecondRunAndExistingFiles(AdoptCase):
    def test_a_second_run_changes_nothing(self) -> None:
        self.repo()
        self.assertEqual(self.adopt("--write").returncode, 0)
        before = snapshot(self.root)
        worktrees = git(self.root, "worktree", "list").stdout
        for args in (("--write",), ()):
            result = self.adopt(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(result.stdout.startswith("NOTHING TO DO"), result.stdout)
            self.assertEqual(snapshot(self.root), before)
        self.assertEqual(git(self.root, "worktree", "list").stdout, worktrees)

    def test_existing_files_are_kept_and_reported(self) -> None:
        self.repo()
        mine = {
            "opencode.json": '{"mine": true}\n',
            "docs/PROJECT_STATE.md": "# my own state\n",
            ".opencode/agents/demo-grunt.md": "my grunt\n",
        }
        for rel, text in mine.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        result = self.adopt("--write")
        self.assertEqual(result.returncode, 0, result.stderr)
        for rel, text in mine.items():
            self.assertEqual((self.root / rel).read_text(encoding="utf-8"), text, rel)
            self.assertRegex(result.stdout, rf"kept\s+{rel}")
        self.assertTrue((self.root / "tasks/BACKLOG.md").is_file())

    def test_an_existing_settings_file_is_used_not_replaced(self) -> None:
        self.repo()
        text = '[project]\nname = "mine"\n\n[slots]\ndir = "../other-slots"\nbuild = [1]\n'
        (self.root / "agent-workflow.toml").write_text(text, encoding="utf-8")
        result = self.adopt("--write")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "agent-workflow.toml").read_text(encoding="utf-8"), text)
        self.assertTrue((self.root / ".opencode/agents/mine-implement.md").is_file())
        self.assertTrue((self.tmp / "other-slots" / "slot-1").is_dir())

    def test_a_wrong_settings_file_is_refused_with_the_key_named(self) -> None:
        self.repo()
        (self.root / "agent-workflow.toml").write_text('[project]\nname = "x"\nbogus = 1\n', encoding="utf-8")
        result = self.adopt("--write")
        self.assertEqual(result.returncode, 2)
        self.assertIn("bogus", result.stderr)
        self.assertFalse((self.root / "opencode.json").exists())

    def test_gitignore_keeps_its_lines_and_gets_only_the_missing_ones(self) -> None:
        self.repo()
        (self.root / ".gitignore").write_text("build/\n.agents/", encoding="utf-8")
        self.assertEqual(self.adopt("--write").returncode, 0)
        lines = (self.root / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines, ["build/", ".agents/", "/BRIEF.md"])


class PluginHooks(unittest.TestCase):
    """hooks/hooks.json wires the four hooks, and each is silent outside a project."""

    PLUGIN = SCRIPTS.parent
    WIRED = {"PreToolUse": "protect.py", "PostToolUse": {"fmt_one.py", "context_meter.py"},
             "SessionStart": "handover.py"}

    def commands(self) -> list[tuple[str, str]]:
        data = json.loads((self.PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        return [
            (event, hook["command"])
            for event, groups in data["hooks"].items()
            for group in groups
            for hook in group["hooks"]
        ]

    def test_every_hook_runs_a_script_of_the_plugin_by_its_root_variable(self) -> None:
        found = {}
        for event, command in self.commands():
            match = re.fullmatch(r'python "\$\{CLAUDE_PLUGIN_ROOT\}/scripts/(\w+\.py)"', command)
            self.assertIsNotNone(match, command)
            self.assertTrue((SCRIPTS / match.group(1)).is_file(), command)
            found.setdefault(event, set()).add(match.group(1))
        self.assertEqual(found, {"PreToolUse": {"protect.py"},
                                 "PostToolUse": {"fmt_one.py", "context_meter.py"},
                                 "SessionStart": {"handover.py"}})

    def test_every_hook_is_silent_and_exits_zero_in_a_folder_without_settings(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="nohook ")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "x.py").write_text("x = 1\n", encoding="utf-8")
        transcript = tmp / "transcript.jsonl"
        transcript.write_text(
            json.dumps({"cwd": str(tmp), "message": {"usage": {"input_tokens": 999999}}}) + "\n",
            encoding="utf-8",
        )
        stdin = json.dumps({
            "cwd": str(tmp), "session_id": "s1", "transcript_path": str(transcript),
            "tool_input": {"file_path": str(tmp / "x.py")}, "hook_event_name": "x",
        })
        for script in ("protect.py", "fmt_one.py", "context_meter.py", "handover.py"):
            with self.subTest(script=script):
                result = subprocess.run(
                    [sys.executable, str(SCRIPTS / script)], input=stdin, cwd=tmp,
                    capture_output=True, text=True, timeout=30,
                )
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
