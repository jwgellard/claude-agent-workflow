#!/usr/bin/env python3
"""Subprocess tests for the Claude Code hooks (A0-6).

Each test runs the hook as a real process inside a temporary fake repository,
pipes one hook JSON object on stdin, and checks the exit code, stdout and
stderr. ``protect.py`` and ``handover.py`` resolve paths from files they never
have to touch, so the planted repository only needs an ``agent-workflow.toml``
and the files the case names. ``fmt_one.py`` needs a real rustfmt; that one case is
skipped when rustfmt is not on PATH.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

AGENTS = Path(__file__).resolve().parent.parent
SCRIPTS = AGENTS
sys.path.insert(0, str(AGENTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from support import write_config  # noqa: E402
PROTECT = AGENTS / "protect.py"
FMT_ONE = AGENTS / "fmt_one.py"
HANDOVER = AGENTS / "handover.py"

WINDOWS = os.name == "nt"
RUSTFMT = shutil.which("rustfmt")

HANDOVER_PREFIX = (
    "Handover from docs/PROJECT_STATE.md (re-injected after compaction):"
)


def run_hook(script: Path, payload, cwd: str, env: dict | None = None, text_input: str | None = None) -> subprocess.CompletedProcess:
    """Run one hook as a process, feeding *payload* as JSON on stdin."""
    stdin = text_input if text_input is not None else json.dumps(payload)
    return subprocess.run(
        [sys.executable, str(script)],
        input=stdin,
        capture_output=True,
        text=True,
        cwd=cwd,
        env=dict(os.environ) if env is None else env,
        timeout=30,
    )


class ProtectTests(unittest.TestCase):
    """Each protected rule and each escape hatch, as processes."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="hooks test "))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "repo"
        write_config(self.root)

    def write(self, rel: str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("planted\n", encoding="utf-8")
        return path

    def protect(self, path, allow: str | None = None) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env.pop("AW_ALLOW_PROTECTED", None)
        if allow is not None:
            env["AW_ALLOW_PROTECTED"] = allow
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Edit",
            "tool_input": {"file_path": str(path)},
        }
        return run_hook(PROTECT, payload, str(self.root), env=env)

    def test_every_protected_rule_blocks_and_names_its_rule(self) -> None:
        cases = [
            ("rust-toolchain.toml", "rust-toolchain.toml"),
            ("Cargo.lock", "Cargo.lock"),
            ("deny.toml", "deny.toml"),
            ("Cargo.toml", "Cargo.toml"),
            ("crates/crpg-contracts/src/lib.rs", "crpg-contracts"),
            (".github/workflows/ci.yml", ".github/workflows"),
            ("assets/goldens/level.bin", "goldens"),
            ("data/thing.golden", "*.golden"),
            ("replays/run.replay", "*.replay"),
        ]
        for rel, rule in cases:
            with self.subTest(rel=rel):
                path = self.write(rel)
                result = self.protect(path)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(rel, result.stderr)
                self.assertIn(rule, result.stderr)
                self.assertIn("is protected", result.stderr)
                self.assertIn("AW_ALLOW_PROTECTED", result.stderr)

    def test_crate_manifest_and_ordinary_source_pass(self) -> None:
        allowed = ["crates/crpg-core/Cargo.toml", "crates/crpg-core/src/lib.rs"]
        for rel in allowed:
            with self.subTest(rel=rel):
                path = self.write(rel)
                result = self.protect(path)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, "")

    def test_allowlist_lifts_exactly_the_listed_path(self) -> None:
        lock = self.write("Cargo.lock")
        manifest = self.write("Cargo.toml")
        result = self.protect(lock, allow="Cargo.lock")
        self.assertEqual(result.returncode, 0, result.stderr)
        # The other protected path is still blocked with the same allowlist.
        result = self.protect(manifest, allow="Cargo.lock")
        self.assertEqual(result.returncode, 2, result.stderr)

    def test_allowlist_accepts_a_comma_separated_list(self) -> None:
        manifest = self.write("Cargo.toml")
        lock = self.write("Cargo.lock")
        result = self.protect(manifest, allow="Cargo.lock, Cargo.toml")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.protect(lock, allow="Cargo.lock, Cargo.toml")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_file_named_goldens_is_not_protected_but_a_goldens_dir_is(self) -> None:
        # A path segment that is a file named "goldens" must not match the rule;
        # only a directory segment named "goldens" protects.
        inside = self.write("assets/goldens/level.bin")
        result = self.protect(inside)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("goldens", result.stderr)

        file_named = self.write("named/goldens")
        result = self.protect(file_named)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")

    @unittest.skipUnless(WINDOWS, "backslash paths only resolve on Windows")
    def test_forward_slash_and_backslash_paths_are_protected(self) -> None:
        self.write("Cargo.lock")
        # Build the strings explicitly: str(Path) already uses backslashes on
        # Windows, so a plain backslash test would not differ from the ordinary
        # cases. Feed one all-forward-slash and one all-backslash path.
        forward = str(self.root).replace("\\", "/") + "/Cargo.lock"
        backslash = str(self.root).replace("/", "\\") + "\\Cargo.lock"
        self.assertNotEqual(forward, backslash)
        for style, candidate in (("forward", forward), ("backslash", backslash)):
            with self.subTest(style=style):
                result = self.protect(candidate)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("Cargo.lock", result.stderr)

    def test_sibling_worktree_path_is_protected(self) -> None:
        sibling = self.tmp / "slot-1"
        sibling.mkdir()
        # A worktree's .git is a file pointing at the main checkout.
        # A worktree carries its own copy of the settings file.
        (sibling / ".git").write_text("gitdir: ../repo/.git/worktrees/slot-1\n", encoding="utf-8")
        write_config(sibling)
        planted = sibling / "Cargo.lock"
        planted.write_text("planted\n", encoding="utf-8")
        result = self.protect(planted)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("Cargo.lock", result.stderr)

    def test_malformed_stdin_exits_zero(self) -> None:
        result = run_hook(PROTECT, None, str(self.root), text_input="not json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("hook error", result.stderr)

    def test_missing_file_path_exits_zero(self) -> None:
        payload = {"hook_event_name": "PreToolUse", "tool_input": {}}
        result = run_hook(PROTECT, payload, str(self.root))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_path_outside_any_project_exits_zero(self) -> None:
        outside = self.tmp / "loose"
        outside.mkdir()
        target = outside / "Cargo.lock"
        target.write_text("planted\n", encoding="utf-8")
        result = self.protect(target)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")


class FmtOneTests(unittest.TestCase):
    """PostToolUse formatting, as processes."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="hooks test "))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "repo"
        write_config(self.root)

    def fmt(self, path, env: dict | None = None) -> subprocess.CompletedProcess:
        payload = {
            "hook_event_name": "PostToolUse",
            "tool_name": "Edit",
            "tool_input": {"file_path": str(path)},
        }
        return run_hook(FMT_ONE, payload, str(self.root), env=env)

    @unittest.skipUnless(RUSTFMT, "rustfmt is not on PATH")
    def test_reformats_badly_formatted_rust_file(self) -> None:
        source = self.root / "messy.rs"
        source.write_text("fn main(){let x=1;println!(\"{}\",x);}\n", encoding="utf-8")
        before = source.read_text(encoding="utf-8")
        result = self.fmt(source)
        self.assertEqual(result.returncode, 0, result.stderr)
        after = source.read_text(encoding="utf-8")
        self.assertNotEqual(after, before)
        self.assertIn("fn main() {\n", after)

    @unittest.skipUnless(RUSTFMT, "rustfmt is not on PATH")
    def test_rustfmt_failure_exits_zero_with_one_stderr_line(self) -> None:
        broken = self.root / "broken.rs"
        broken.write_text("fn main( { this is not rust\n", encoding="utf-8")
        result = self.fmt(broken)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(result.stderr.strip().splitlines()), 1)
        self.assertIn("rustfmt failed", result.stderr)

    def test_missing_rustfmt_exits_zero_with_one_stderr_line(self) -> None:
        source = self.root / "clean.rs"
        source.write_text("fn main() {}\n", encoding="utf-8")
        env = dict(os.environ)
        env["PATH"] = ""
        result = self.fmt(source, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(result.stderr.strip().splitlines()), 1)
        self.assertIn("rustfmt not found", result.stderr)

    def test_ignores_markdown_file(self) -> None:
        notes = self.root / "notes.md"
        notes.write_text("# not rust\nfn main(){}\n", encoding="utf-8")
        result = self.fmt(notes)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(notes.read_text(encoding="utf-8"), "# not rust\nfn main(){}\n")
        self.assertEqual(result.stderr, "")

    def test_malformed_stdin_exits_zero(self) -> None:
        result = run_hook(FMT_ONE, None, str(self.root), text_input="{")
        self.assertEqual(result.returncode, 0, result.stderr)


class HandoverTests(unittest.TestCase):
    """SessionStart handover re-injection, as processes."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="hooks test "))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "repo"
        write_config(self.root)
        self.state = self.root / "docs" / "PROJECT_STATE.md"

    def start(self, cwd=None, text_input: str | None = None) -> subprocess.CompletedProcess:
        payload = {"hook_event_name": "SessionStart", "cwd": str(cwd or self.root)}
        return run_hook(HANDOVER, payload, str(cwd or self.root), text_input=text_input)

    def test_prints_exactly_the_handover_block(self) -> None:
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(
            "# Project state\n\n## Handover\n- alpha\n- beta\n\n## Phase\nPhase body\n",
            encoding="utf-8",
        )
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, HANDOVER_PREFIX + "\n## Handover\n- alpha\n- beta\n")

    def test_missing_block_prints_nothing(self) -> None:
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text("# Project state\n\n## Phase\nPhase body\n", encoding="utf-8")
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_missing_file_prints_nothing(self) -> None:
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_non_utf8_state_file_exits_zero(self) -> None:
        self.state.parent.mkdir(parents=True, exist_ok=True)
        # A lone \xe9 is invalid UTF-8; reading it must not escape as a
        # UnicodeDecodeError. Keep the invalid byte outside the handover block
        # so the printed block (and this assertion) stay deterministic.
        self.state.write_bytes(b"## Handover\n- alpha\n\n## Phase\n- caf\xe9\n")
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, HANDOVER_PREFIX + "\n## Handover\n- alpha\n")

    def test_malformed_stdin_falls_back_to_process_cwd(self) -> None:
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text("## Handover\n- only\n## Phase\n", encoding="utf-8")
        result = self.start(text_input="not json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, HANDOVER_PREFIX + "\n## Handover\n- only\n")


class NoSettingsFileTests(unittest.TestCase):
    """An installed plugin runs every hook everywhere: with no settings file in
    the project each one exits 0 and prints nothing."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="hooks test "))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "plain"
        (self.root / ".git").mkdir(parents=True)
        (self.root / "docs").mkdir()
        (self.root / "docs" / "PROJECT_STATE.md").write_text(
            "## Handover\n- alpha\n", encoding="utf-8")
        self.target = self.root / "Cargo.lock"
        self.target.write_text("x\n", encoding="utf-8")

    def assert_silent(self, result: subprocess.CompletedProcess) -> None:
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "")

    def test_protect_is_silent(self) -> None:
        payload = {"tool_input": {"file_path": str(self.target)}}
        self.assert_silent(run_hook(PROTECT, payload, str(self.root)))

    def test_fmt_one_is_silent(self) -> None:
        source = self.root / "a.rs"
        source.write_text("fn main(){}\n", encoding="utf-8")
        payload = {"tool_input": {"file_path": str(source)}}
        self.assert_silent(run_hook(FMT_ONE, payload, str(self.root)))
        self.assertEqual(source.read_text(encoding="utf-8"), "fn main(){}\n")

    def test_handover_is_silent(self) -> None:
        payload = {"hook_event_name": "SessionStart", "cwd": str(self.root)}
        self.assert_silent(run_hook(HANDOVER, payload, str(self.root)))

    def test_context_meter_is_silent(self) -> None:
        transcript = self.tmp / "t.jsonl"
        transcript.write_text(json.dumps({
            "cwd": str(self.root),
            "message": {"usage": {"input_tokens": 500000}},
        }) + "\n", encoding="utf-8")
        payload = {"session_id": "s1", "transcript_path": str(transcript)}
        result = run_hook(SCRIPTS / "context_meter.py", payload, str(self.root))
        self.assert_silent(result)
        self.assertFalse((self.root / ".agents").exists())


class ConfiguredProtectTests(unittest.TestCase):
    """What is protected comes from the project's file, not from the script."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="hooks test "))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "game"
        write_config(self.root, """\
[project]
name = "samplegame"

[protected]
files = ["game/project.godot"]
dirs = ["game/addons"]
goldens = ["**/goldens/**"]
""")

    def protect(self, rel: str) -> subprocess.CompletedProcess:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n", encoding="utf-8")
        payload = {"tool_input": {"file_path": str(path)}}
        return run_hook(PROTECT, payload, str(self.root))

    def test_configured_file_dir_and_golden_block(self) -> None:
        for rel, rule in (
            ("game/project.godot", "game/project.godot"),
            ("game/addons/x/plugin.cfg", "game/addons/**"),
            ("t/goldens/a.txt", "**/goldens/**"),
        ):
            with self.subTest(rel=rel):
                result = self.protect(rel)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(rule, result.stderr)

    def test_the_old_hard_wired_names_protect_nothing(self) -> None:
        for rel in ("Cargo.lock", "Cargo.toml", "rust-toolchain.toml", "a.golden"):
            with self.subTest(rel=rel):
                result = self.protect(rel)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_broken_settings_file_allows_with_one_stderr_line(self) -> None:
        (self.root / "agent-workflow.toml").write_text("[project]\nname = 3\n", encoding="utf-8")
        result = self.protect("game/project.godot")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("project.name", result.stderr)


class ConfiguredFormatTests(unittest.TestCase):
    """``[[format]]`` runs the project's command on matching files only."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="hooks test "))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "proj"
        self.tool = self.tmp / "upper.py"
        self.tool.write_text(
            "import sys, pathlib\n"
            "p = pathlib.Path(sys.argv[1])\n"
            "p.write_text(p.read_text(encoding='utf-8').upper(), encoding='utf-8')\n",
            encoding="utf-8",
        )

    def config(self, formats: str) -> None:
        write_config(self.root, '[project]\nname = "p"\n' + formats)

    def fmt(self, rel: str) -> tuple[Path, subprocess.CompletedProcess]:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("abc\n", encoding="utf-8")
        payload = {"tool_input": {"file_path": str(path)}}
        return path, run_hook(FMT_ONE, payload, str(self.root))

    def test_matching_file_is_formatted_by_the_configured_command(self) -> None:
        run = f'"{Path(sys.executable).as_posix()}" "{self.tool.as_posix()}" {{file}}'
        self.config(f"\n[[format]]\nfiles = ['**/*.gd']\nrun = '{run}'\n")
        path, result = self.fmt("game/a.gd")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(path.read_text(encoding="utf-8"), "ABC\n")
        other, result = self.fmt("game/a.txt")
        self.assertEqual(other.read_text(encoding="utf-8"), "abc\n")
        self.assertEqual(result.stderr, "")

    def test_no_format_table_does_nothing(self) -> None:
        self.config("")
        path, result = self.fmt("game/a.gd")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(path.read_text(encoding="utf-8"), "abc\n")

    def test_path_with_a_space_needs_no_quoting(self) -> None:
        run = f'"{Path(sys.executable).as_posix()}" "{self.tool.as_posix()}" {{file}}'
        self.config(f"\n[[format]]\nfiles = ['**/*.gd']\nrun = '{run}'\n")
        path, result = self.fmt("my game/a b.gd")
        self.assertEqual(path.read_text(encoding="utf-8"), "ABC\n")

    def test_failing_command_exits_zero_with_one_stderr_line(self) -> None:
        run = f'"{Path(sys.executable).as_posix()}" -c "import sys; sys.exit(3)" {{file}}'
        self.config(f"\n[[format]]\nfiles = ['**/*.gd']\nrun = '{run}'\n")
        _path, result = self.fmt("a.gd")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(result.stderr.strip().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
