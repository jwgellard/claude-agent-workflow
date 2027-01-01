#!/usr/bin/env python3
"""Tests for brief.py.

Unit tests call the parser and builder directly on synthetic text against a
planted ``agent-workflow.toml``; CLI tests copy the scripts into a throwaway
project, then run brief.py as a real process and inspect text and JSON. The
project is called "demo" and has no real task files, so every case uses the
fixtures in ``fixtures/brief`` or inline text.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent
FIXTURE = HERE / "fixtures" / "brief" / "T900.md"

sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(HERE))
import brief  # noqa: E402
import verify_task  # noqa: E402
import workflow_config  # noqa: E402
from support import DEMO_TOML, write_config  # noqa: E402

SCRIPT_FILES = ("brief.py", "recall.py", "workflow_config.py")

# A project with units, protected paths and gates, and one with none of them.
UNITS_TOML = DEMO_TOML + """
[[gate]]
name = "fmt"
run = "cargo fmt --all -- --check"

[[gate]]
name = "test"
run = "cargo test -p {unit}"
when = ["**/*.rs"]
"""
BARE_TOML = '''[project]
name = "bare"
'''


def make_project(toml: str = UNITS_TOML, units: tuple[str, ...] = ("demo", "other"),
                 instructions: tuple[str, ...] = ("AGENTS.md",)):
    """A throwaway project folder with the settings planted; returns
    (folder to delete, loaded Config)."""
    tmp = Path(tempfile.mkdtemp(prefix="brief_"))
    root = tmp / "repo"
    write_config(root, toml)
    for unit in units:
        (root / "crates" / unit).mkdir(parents=True)
    for name in instructions:
        (root / name).write_text("rules\n", encoding="utf-8")
    return tmp, workflow_config.load(root)


class ProjectSections(unittest.TestCase):
    """`[[brief_section]]`: the output of the project's own command, in the brief."""

    TEXT = "# T1 — A thing\n\n## Interface\n\nx\n\n## Test\n\n`run it`\n"

    def built(self, script: str, extra: str = "") -> str:
        toml = BARE_TOML + (
            '\n[[brief_section]]\nheading = "What we know"\n'
            'run = "{python} say.py {task} {task_file}"\n' + extra)
        tmp, cfg = make_project(toml, units=())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        (cfg.root / "say.py").write_text(script, encoding="utf-8")
        text, _ = brief.build("T1", self.TEXT, cfg)
        return text

    def test_output_becomes_the_section_after_the_interface(self) -> None:
        text = self.built("import os, sys\nprint('é', sys.argv[1], sys.argv[2])\nprint(os.environ['AW_REPO'])\n")
        section = text.split("## What we know\n")[1].split("\n\n## ")[0]
        self.assertIn("é T1 ", section)
        self.assertIn("T1.md", section)
        self.assertEqual(len(section.splitlines()), 2)
        self.assertLess(text.index("## Interface"), text.index("## What we know"))
        self.assertLess(text.index("## What we know"), text.index("## Example to follow"))

    def test_a_failing_silent_or_slow_command_says_so_and_the_brief_stands(self) -> None:
        for script, extra, words in (
            ("import sys\nprint('half')\nsys.exit('broken graph')\n", "", "exited 1: broken graph"),
            ("", "", "Nothing found."),
            ("import time\ntime.sleep(30)\n", "timeout = 1\n", "ran over 1 s"),
        ):
            with self.subTest(words):
                text = self.built(script, extra)
                self.assertIn(words, text.split("## What we know\n")[1].split("\n\n")[0])
                self.assertIn("## Report", text)
                self.assertNotIn("half", text)

    def test_a_missing_program_and_no_sections(self) -> None:
        cfg = workflow_config.BriefSection("X", "no-such-program-here")
        tmp, project = make_project(BARE_TOML, units=())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        self.assertIn("Not available", brief.project_section(cfg, "T1", project)[1])
        self.assertNotIn("Not available", brief.build("T1", self.TEXT, project)[0])


def run_git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


class TempRepo:
    """A temp git project with the scripts beside its settings file."""

    def __init__(self, toml: str = UNITS_TOML) -> None:
        self.tmp, self.cfg = make_project(toml)
        self.root = self.cfg.root
        (self.root / "tools" / "agents").mkdir(parents=True)
        for name in SCRIPT_FILES:
            shutil.copy(TOOLS / name, self.root / "tools" / "agents" / name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def close(self) -> None:
        shutil.rmtree(self.tmp, True)

    def write_task(self, task_id: str, text: str) -> Path:
        path = self.root / "tasks" / f"{task_id}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="")
        return path

    def run_brief(self, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
        merged = {k: v for k, v in os.environ.items() if not k.startswith("AW_")}
        merged.update(env or {})
        return subprocess.run(
            [sys.executable, str(self.root / "tools" / "agents" / "brief.py"), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=str(self.root),
            env=merged,
        )


class Classification(unittest.TestCase):
    CONTRACT = [
        "Exact contract — 2026-10-05 (UTC)",
        "Re-contract — 2026-10-04 (UTC): the `net-quic` crate",
        "Contract amendment — 2026-10-06 (UTC): stall cases",
        "Amendment — 2026-01-01 (UTC)",
        "Task",
        "Task / Crate(s) / Purpose",
        "Crate(s)",
        "Purpose",
        "Purpose (as recorded in spec §24 and the backlog)",
        "Interface",
        "Interface — exact transfer/version gate",
        "2. Interface (exact public Rust)",
        "Behaviour",
        "Behaviour to preserve in the later executable contract",
        "Behaviour / suites (`crates/net/tests/conformance.rs` + support)",
        "Constraints",
        "Constraints on all children",
        "Test",
        "Test — requirements for the executable contract, not runnable today",
        "Tests",
        "Tests (`crates/data/tests/combat_content.rs`; reserved by T016)",
        "Tests (reserved by T016: `combat` and `combat_persistence`)",
        "C§8. Tests (`crates/net-quic/tests/quic.rs`, public API only)",
        "7. Test",
        "10. Definition of done",
        "Definition of done",
        "Definition of done — later implementation",
        "11. Out of scope",
        "Out of scope (later work; do not expand into it)",
        "Read first",
        "Read first (all children)",
        "Decision",
        "What must not change",
        "1. Decisions this contract makes",
    ]
    HISTORY = [
        "Agent log",
        "Amendment decisions — 2026-10-06 (UTC)",
        "Decisions — 2026-10-05 (UTC)",
        "Decisions on the revised questions — 2026-10-04 (UTC)",
        "Reading decisions",
        "Implementation blocker and decision — 2026-10-05 (UTC)",
        "Completion record — 2026-10-06 (UTC)",
        "CI follow-up — 2026-10-05 (UTC): Windows relay timing",
        "Open questions (revised) — 2026-10-04",
        "Next contract needs",
        "Downstream — 2026-10-04 (UTC): the `net-quic` split",
        "History",
        "Dependency record and approval request (H-dep)",
        "3. Host save payload v1 layout (normative)",
        "5. Determinism and the gate-10 claim",
        "Whatever unknown heading",
    ]

    # Every `##` section of the fixture, so a wrong kind anywhere fails.
    FIXTURE_KINDS = {
        "Task / Crate(s) / Purpose": "contract",
        "Crate(s)": "contract",
        "Purpose": "contract",
        "2. Interface (exact public Rust)": "contract",
        "4. Behaviour": "contract",
        "5. Determinism and the gate-10 claim": "history",
        "7. Test": "contract",
        "Tests": "contract",
        "10. Definition of done": "contract",
        "11. Out of scope": "contract",
        "12. Open questions for the user": "history",
        "Agent log": "history",
        "Exact contract — 2026-10-05 (UTC)": "contract",
        "Decisions — 2026-10-05 (UTC)": "history",
        "Re-contract — 2026-10-06 (UTC): the second contract": "contract",
        "Contract amendment — 2026-10-07 (UTC)": "contract",
        "Amendment decisions — 2026-10-07 (UTC)": "history",
        "Reading decisions": "history",
        "Implementation blocker — 2026-10-07 (UTC)": "history",
        "Completion record — 2026-10-07 (UTC)": "history",
        "CI follow-up — 2026-10-07 (UTC): timing": "history",
        "Open questions (revised) — 2026-10-04": "history",
        "Next contract needs": "history",
        "Downstream — 2026-10-04 (UTC): the split": "history",
        "History": "history",
        "Dependency record — 2026-10-05 (UTC)": "history",
        "Whatever unknown heading": "history",
    }

    def test_every_contract_heading(self) -> None:
        for heading in self.CONTRACT:
            self.assertEqual(brief.classify_heading(heading), "contract", heading)

    def test_every_history_heading(self) -> None:
        for heading in self.HISTORY:
            self.assertEqual(brief.classify_heading(heading), "history", heading)

    def test_fixture_sections_are_classified(self) -> None:
        text = FIXTURE.read_text(encoding="utf-8")
        _, sections, _ = brief.parse(text)
        kinds = {section["text"]: brief.classify_heading(section["text"]) for section in sections}
        self.assertEqual(kinds, self.FIXTURE_KINDS)

    def test_plural_tests_heading_is_contract(self) -> None:
        # `## Tests` became a contract heading in review item 1.
        for heading in ("Tests", "Tests (`crates/data/tests/combat_content.rs`; reserved by T016)"):
            self.assertEqual(brief.classify_heading(heading), "contract", heading)


class DecisionSections(unittest.TestCase):
    """The narrowed decision rule of A0-3b attempt 2.

    `Decision` (exactly), `Decisions this contract makes…` and
    `What must not change…` are base contract; every other `…decision…`
    heading stays history, so a task's decision log is not mistaken for its
    contract.
    """

    CONTRACT = (
        "Decision",
        "What must not change",
        "1. Decisions this contract makes",
        "Decision: the journal cache",
        "What must not change (ADR-0017)",
    )
    HISTORY = (
        "Decision already made",
        "Decision output",
        "Decision to make",
        "Decisions — 2026-10-04 (UTC)",
        "Decisions (D19–D26)",
        "Amendment decisions",
        "Amendment decisions — 2026-10-06 (UTC)",
        "Reading decisions",
        "Implementation blocker and decision — 2026-10-05 (UTC)",
    )

    def test_narrow_rule_pins_the_headings(self) -> None:
        for heading in self.CONTRACT:
            self.assertEqual(brief.classify_heading(heading), "contract", heading)
        for heading in self.HISTORY:
            self.assertEqual(brief.classify_heading(heading), "history", heading)

    def test_brief_names_both_decision_sections_in_file_order(self) -> None:
        text = textwrap.dedent(
            """\
            # T097 — decision sections

            ## Task

            base task

            ## Decision

            The one decision.

            ## Decisions — 2026-10-05 (UTC)

            history

            ## What must not change

            Stays.

            ## Agent log

            history
            """
        )
        tmp, cfg = make_project()
        self.addCleanup(shutil.rmtree, tmp, True)
        _, sections, _ = brief.parse(text)
        current = brief.select_current(sections)
        by_text = {section["text"]: section for section in current}
        self.assertEqual(
            [section["text"] for section in current],
            ["Task", "Decision", "What must not change"],
        )

        built, document = brief.build("T097", text, cfg)
        contract_line = next(line for line in built.splitlines() if line.startswith("Contract:"))
        decision = brief.section_reference("T097", by_text["Decision"])
        unchanged = brief.section_reference("T097", by_text["What must not change"])
        self.assertIn(decision, contract_line)
        self.assertIn(unchanged, contract_line)
        self.assertLess(contract_line.index(decision), contract_line.index(unchanged))
        self.assertIn(f"- {decision}", built)
        self.assertIn(f"- {unchanged}", built)
        self.assertLess(built.index(f"- {decision}"), built.index(f"- {unchanged}"))
        self.assertNotIn("Decisions — 2026-10-05", built)
        for section in document["sections"]:
            if section["heading"] in ("Decision", "What must not change"):
                self.assertEqual(section["kind"], "contract")
                self.assertTrue(section["current"])


class CurrentContract(unittest.TestCase):
    TEXT = textwrap.dedent(
        """\
        # T900 — fixture

        ## Task

        base task

        ## Exact contract — 2026-01-01 (UTC)

        old exact

        ## Amendment — 2026-01-02 (UTC)

        old amendment

        ## Re-contract — 2026-01-03 (UTC): second

        new exact

        ## Contract amendment — 2026-01-04 (UTC)

        new amendment

        ## Agent log

        history
        """
    )

    def test_last_exact_wins_and_only_later_amendments_join(self) -> None:
        _, sections, _ = brief.parse(self.TEXT)
        current = [section["text"] for section in brief.select_current(sections)]
        self.assertEqual(
            current,
            ["Re-contract — 2026-01-03 (UTC): second", "Contract amendment — 2026-01-04 (UTC)"],
        )

    def test_base_sections_fallback(self) -> None:
        text = textwrap.dedent(
            """\
            # T900 — base fixture

            ## Task

            base task

            ## Interface

            base interface

            ## Behaviour

            base behaviour

            ## Agent log

            history

            ## Decisions — 2026-01-01 (UTC)

            history
            """
        )
        _, sections, _ = brief.parse(text)
        current = [section["text"] for section in brief.select_current(sections)]
        self.assertEqual(current, ["Task", "Interface", "Behaviour"])

    def test_fixture_current_is_last_exact_plus_amendment(self) -> None:
        text = FIXTURE.read_text(encoding="utf-8")
        _, sections, _ = brief.parse(text)
        current = [section["text"] for section in brief.select_current(sections)]
        self.assertEqual(
            current,
            ["Re-contract — 2026-10-06 (UTC): the second contract", "Contract amendment — 2026-10-07 (UTC)"],
        )


class InterfaceExtraction(unittest.TestCase):
    def setUp(self) -> None:
        self.text = FIXTURE.read_text(encoding="utf-8")
        self.headings, self.sections, _ = brief.parse(self.text)
        self.current = brief.select_current(self.sections)

    def test_interface_is_byte_exact_and_amendment_appended(self) -> None:
        interface = brief.build_interface(self.text, self.headings, self.current)
        self.assertTrue(
            interface.startswith("\n```rust\npub fn demo1() -> i32 { 11 }\n```\n\n"),
            repr(interface[:120]),
        )
        self.assertIn("From Contract amendment — 2026-10-07 (UTC):\n", interface)
        self.assertTrue(
            interface.endswith("\n```rust\npub fn demo2() -> i32 { 2 }\n```\n\n"),
            repr(interface[-120:]),
        )
        # The earlier, superseded Exact contract's Interface must not appear.
        self.assertNotIn("pub fn demo() -> i32 { 1 }", interface)

    def test_brief_copies_the_code_block(self) -> None:
        tmp, cfg = make_project()
        self.addCleanup(shutil.rmtree, tmp, True)
        built, _ = brief.build("T900", self.text, cfg)
        self.assertIn("```rust\npub fn demo1() -> i32 { 11 }\n```", built)

    def test_no_interface_placeholder(self) -> None:
        text = "# T900 — x\n\n## Task\n\nbase task\n"
        headings, sections, _ = brief.parse(text)
        current = brief.select_current(sections)
        self.assertEqual(
            brief.build_interface(text, headings, current),
            "<MANAGER: no Interface section found>",
        )

    def test_only_an_amendment_appends_an_interface(self) -> None:
        # Base sections are the current contract here, and `## Behaviour`
        # carries an `Interface` subsection: it must not be appended.
        text = textwrap.dedent(
            """\
            # T900 — append fixture

            ## Interface

            ```rust
            pub fn base() -> i32 { 0 }
            ```

            ## Behaviour

            ### Loader integration (V Interface)

            prose

            ## Tests

            ```text
            cargo test -p demo --locked
            ```

            ## Agent log

            history
            """
        )
        headings, sections, _ = brief.parse(text)
        current = brief.select_current(sections)
        interface = brief.build_interface(text, headings, current)
        self.assertIn("pub fn base() -> i32 { 0 }", interface)
        self.assertNotIn("From ", interface)
        self.assertNotIn("Loader integration", interface)

    def test_brief_does_not_append_a_base_section(self) -> None:
        # A base `Behaviour` section with an `Interface` subsection is not an
        # amendment: the built brief must not carry it.
        text = textwrap.dedent(
            """\
            # T012 — base sections

            ## Interface

            ```text
            base interface
            ```

            ## Behaviour

            ### Loader integration and authority (V Interface)

            prose
            """
        )
        tmp, cfg = make_project()
        self.addCleanup(shutil.rmtree, tmp, True)
        built, _ = brief.build("T012", text, cfg)
        self.assertNotIn("From Behaviour:", built)
        interface = built.split("## Interface", 1)[1].split("\n## ", 1)[0]
        self.assertIn("base interface", interface)
        self.assertNotIn("Loader integration and authority", interface)


class AcceptanceExtraction(unittest.TestCase):
    def setUp(self) -> None:
        tmp, self.cfg = make_project()
        self.addCleanup(shutil.rmtree, tmp, True)
        tmp, self.bare = make_project(BARE_TOML)
        self.addCleanup(shutil.rmtree, tmp, True)

    def acceptance(self, text: str, cfg, units: list[str]) -> str:
        headings, sections, _ = brief.parse(text)
        current = brief.select_current(sections)
        return brief.extract_acceptance(text, headings, current, cfg, units)

    def test_gates_then_contract_commands_deduplicated(self) -> None:
        text = FIXTURE.read_text(encoding="utf-8")
        body = self.acceptance(text, self.cfg, ["demo"])
        self.assertEqual(
            body.splitlines(),
            [
                "- gate fmt: cargo fmt --all -- --check",
                "- gate test: cargo test -p demo",
                "- cargo clippy -p demo --all-targets --locked -- -D warnings",
                "- python tools/lint/deps.py",
                "Passing the tests that exist is not done. Done is the contract's "
                "Behaviour, with a",
                "test for each numbered item.",
            ],
        )
        self.assertNotIn("git diff --check", body)
        self.assertNotIn("host_quic", body)
        self.assertNotIn("preflight", body)

    def test_a_gate_with_a_unit_runs_once_per_unit_or_keeps_the_placeholder(self) -> None:
        text = "# T900 — x\n\n## Task\n\nbase task\n"
        both = self.acceptance(text, self.cfg, ["demo", "other"]).splitlines()
        self.assertIn("- gate test: cargo test -p demo", both)
        self.assertIn("- gate test: cargo test -p other", both)
        none = self.acceptance(text, self.cfg, []).splitlines()
        self.assertIn("- gate test: cargo test -p {unit}", none)

    def test_no_gates_and_no_commands_is_a_placeholder(self) -> None:
        text = "# T900 — x\n\n## Task\n\nbase task\n\n## Test\n\nno fence here\n"
        body = self.acceptance(text, self.bare, [])
        self.assertTrue(body.startswith("- <MANAGER: acceptance commands>\n"), body)

    def test_gates_alone_complete_the_section(self) -> None:
        text = "# T900 — x\n\n## Task\n\nbase task\n\n## Test\n\nno fence here\n"
        body = self.acceptance(text, self.cfg, [])
        self.assertNotIn("<MANAGER", body)
        self.assertTrue(body.startswith("- gate fmt: cargo fmt --all -- --check\n"), body)

    def test_a_project_without_gates_keeps_the_contract_commands(self) -> None:
        # Without gates, only the generic command words are recognised.
        text = FIXTURE.read_text(encoding="utf-8")
        body = self.acceptance(text, self.bare, [])
        self.assertEqual(body.splitlines()[0], "- python tools/lint/deps.py")
        self.assertNotIn("cargo", body)

    def test_nested_tests_subsection_in_a_built_brief(self) -> None:
        # `#### C§8.7 Commands` sits under `### C§8. Tests` inside the exact
        # contract; both need a numbered/lettered prefix to be recognised.
        text = (HERE / "fixtures" / "brief" / "T901.md").read_text(encoding="utf-8")
        built, _ = brief.build("T901", text, self.cfg)
        self.assertNotIn("<MANAGER: acceptance commands>", built)
        self.assertIn("- cargo test -p demo --locked\n", built)
        self.assertIn("- python tools/lint/deps.py\n", built)

    def test_definition_of_done_subsection_with_bash_and_pwsh(self) -> None:
        text = (HERE / "fixtures" / "brief" / "T901.md").read_text(encoding="utf-8")
        lines = self.acceptance(text, self.cfg, ["demo"]).splitlines()
        self.assertNotIn("- <MANAGER: acceptance commands>", lines)
        # The lettered-prefix `Definition of done` subsection.
        self.assertIn("- bash tools/preflight.sh --crate demo", lines)
        self.assertIn("- pwsh -File tools/preflight.ps1 -Crate demo", lines)
        # A plural `Tests` heading and the commands nested inside it.
        self.assertIn("- cargo test -p demo --locked", lines)
        self.assertIn("- python tools/lint/deps.py", lines)
        self.assertEqual(lines.count("- cargo test -p demo --locked"), 1)
        self.assertNotIn("- git diff --check", lines)
        self.assertNotIn("- pub fn demo() -> i32 { 9 }", lines)


class Placeholders(unittest.TestCase):
    @staticmethod
    def section_body(built: str, heading: str) -> str:
        lines = built.splitlines()
        body: list[str] = []
        for line in lines[lines.index(heading) + 1 :]:
            if line.startswith("## "):
                break
            body.append(line)
        while body and not body[-1].strip():
            body.pop()
        return "\n".join(body)

    def setUp(self) -> None:
        tmp, self.cfg = make_project()
        self.addCleanup(shutil.rmtree, tmp, True)

    def test_placeholders_present_and_no_invented_goal(self) -> None:
        text = FIXTURE.read_text(encoding="utf-8")
        built, _ = brief.build("T900", text, self.cfg)
        for heading in ("## Goal", "## Files you own", "## Out of scope", "## Size budget"):
            self.assertIn(heading, built)
        self.assertIn("## Example to follow (follow-on tasks)", built)
        self.assertEqual(self.section_body(built, "## Goal"), "<MANAGER: goal>")

    def test_placeholder_bodies_are_exact_and_distinct(self) -> None:
        text = FIXTURE.read_text(encoding="utf-8")
        built, _ = brief.build("T900", text, self.cfg)
        self.assertEqual(
            self.section_body(built, "## Example to follow (follow-on tasks)"),
            "<MANAGER: example to follow>",
        )
        self.assertEqual(self.section_body(built, "## Out of scope"), "<MANAGER: out of scope>")
        self.assertEqual(self.section_body(built, "## Size budget"), "<MANAGER: size budget>")
        self.assertEqual(self.section_body(built, "## Goal"), "<MANAGER: goal>")

    def test_fixed_sections_substitute_the_id(self) -> None:
        text = FIXTURE.read_text(encoding="utf-8")
        built, _ = brief.build("T900", text, self.cfg)
        self.assertIn("commit once as `T900: <summary>`", built)
        self.assertIn("Reply in this format, at most 40 lines:", built)

    def test_no_project_name_is_hard_wired(self) -> None:
        # The script names no project, language or engine.
        source = (TOOLS / "brief.py").read_text(encoding="utf-8").lower()
        for word in ("crpg", "cargo", "rust", "godot", "preflight"):
            self.assertNotIn(word, source)


class StopText(unittest.TestCase):
    def stop(self, toml: str) -> str:
        tmp, cfg = make_project(toml)
        self.addCleanup(shutil.rmtree, tmp, True)
        built, _ = brief.build("T900", "# T900 — x\n\n## Task\n\nbase\n", cfg)
        return Placeholders.section_body(built, "## Stop and report instead of working around if")

    def test_built_from_the_protected_settings(self) -> None:
        text = self.stop(UNITS_TOML)
        self.assertEqual(
            text,
            "the contract is ambiguous · a second unit is needed · a dependency is missing · "
            "a golden would change that Permissions does not grant (**/goldens/**, **/*.golden, **/*.replay) · "
            "a test would have to be weakened · an edit to a protected path "
            "(agent-workflow.toml, Cargo.toml, **/rust-toolchain.toml, **/Cargo.lock, "
            "**/deny.toml, crates/crpg-contracts/, .github/workflows/).",
        )

    def test_the_settings_file_is_always_protected(self) -> None:
        text = self.stop(BARE_TOML)
        self.assertEqual(
            text,
            "the contract is ambiguous · a file outside Files you own is needed · "
            "a dependency is missing · a test would have to be weakened · "
            "an edit to a protected path (agent-workflow.toml).",
        )
        listed = self.stop(
            BARE_TOML + '[protected]\nfiles = ["agent-workflow.toml", "game/project.godot"]\n'
        )
        self.assertEqual(listed.count("agent-workflow.toml"), 1)
        self.assertIn("game/project.godot", listed)

    def test_goldens_clause_only_when_goldens_are_configured(self) -> None:
        self.assertNotIn("golden", self.stop(BARE_TOML))
        self.assertIn("golden", self.stop(UNITS_TOML))


class Units(unittest.TestCase):
    """Units from `[units] pattern`: paths and existing unit folders."""

    TASK = textwrap.dedent(
        """\
        # T910 — units

        ## Task / Unit(s) / Purpose

        Works in `crates/demo/src/lib.rs` and the `other` unit; mentions
        `crates/missing/x.rs` too, and a plain word demo in prose.

        ## Interface

        ```text
        x
        ```
        """
    )

    def setUp(self) -> None:
        tmp, self.cfg = make_project(instructions=("AGENTS.md", "CLAUDE.md"))
        self.addCleanup(shutil.rmtree, tmp, True)
        (self.cfg.root / "crates" / "demo" / "AGENTS.md").write_text("x\n", encoding="utf-8")

    def test_units_come_from_the_pattern_and_existing_folders(self) -> None:
        _, sections, _ = brief.parse(self.TASK)
        self.assertEqual(
            brief.extract_units(self.cfg, self.TASK, sections),
            ["demo", "other", "missing"],
        )

    def test_a_pattern_elsewhere_than_crates(self) -> None:
        tmp, cfg = make_project('[project]\nname = "g"\n[units]\npattern = "game/systems/{unit}"\n')
        self.addCleanup(shutil.rmtree, tmp, True)
        (cfg.root / "game" / "systems" / "ai").mkdir(parents=True)
        text = "# T1 — x\n\n## Task\n\nEdits `game/systems/net/a.gd` and the `ai` system.\n"
        _, sections, _ = brief.parse(text)
        self.assertEqual(brief.extract_units(cfg, text, sections), ["net", "ai"])
        built, document = brief.build("T1", text, cfg)
        self.assertEqual(document["units"], ["net", "ai"])
        self.assertIn("- `game/systems/net/**`", built)
        self.assertIn("- `game/systems/ai/**`", built)

    def test_files_you_own_lists_each_unit_and_the_task_file(self) -> None:
        built, document = brief.build("T910", self.TASK, self.cfg)
        self.assertEqual(document["units"], ["demo", "other", "missing"])
        self.assertEqual(
            Placeholders.section_body(built, "## Files you own"),
            "- `crates/demo/**`\n- `crates/other/**`\n- `crates/missing/**`\n"
            "- `tasks/T910.md` (the completion record section only)\n"
            "Anything else fails the scope check. Ask instead.",
        )

    def test_read_first_names_only_instruction_files_that_exist(self) -> None:
        built, _ = brief.build("T910", self.TASK, self.cfg)
        read_first = Placeholders.section_body(built, "## Read first, and nothing else unless you must")
        lines = read_first.splitlines()
        self.assertEqual(lines[:3], ["- AGENTS.md", "- CLAUDE.md", "- crates/demo/AGENTS.md"])
        self.assertNotIn("crates/other/AGENTS.md", read_first)

    def test_the_tasks_folder_comes_from_the_settings(self) -> None:
        tmp, cfg = make_project('[project]\nname = "g"\n[paths]\ntasks = "work/items"\n')
        self.addCleanup(shutil.rmtree, tmp, True)
        built, _ = brief.build("T1", "# T1 — x\n\n## Task\n\nbase\n", cfg)
        self.assertIn('work/items/T1.md §"Task"', built)
        self.assertIn("- `work/items/T1.md` (the completion record", built)
        self.assertNotIn("tasks/T1.md", built)


class WithoutUnits(unittest.TestCase):
    """A project with no `[units]` table still gets a complete brief."""

    TASK = textwrap.dedent(
        """\
        # T920 — no units

        ## Task

        Add the combat scene.

        ## Exact contract — 2026-12-01 (UTC)

        ### Interface

        ```text
        func hit() -> int
        ```

        ### Files you own

        - `game/src/combat.gd` and `game/src/{foe,hero}.gd`
        - `game/scenes/**`
        ```text
        game/src/extra.gd
        ```

        ### Behaviour

        1. It hits.

        ### Tests

        ```text
        godot --headless --check-only
        ```
        """
    )
    TOML = BARE_TOML + """
[[gate]]
name = "parse"
run = "godot --headless --check-only"
"""

    def setUp(self) -> None:
        tmp, self.cfg = make_project(self.TOML, units=())
        self.addCleanup(shutil.rmtree, tmp, True)

    def test_files_you_own_comes_from_the_contracts_own_list(self) -> None:
        built, document = brief.build("T920", self.TASK, self.cfg)
        self.assertEqual(document["units"], [])
        self.assertEqual(
            Placeholders.section_body(built, "## Files you own"),
            "- `game/src/combat.gd`\n- `game/src/foe.gd`\n- `game/src/hero.gd`\n"
            "- `game/scenes/**`\n- `game/src/extra.gd`\n"
            "- `tasks/T920.md` (the completion record section only)\n"
            "Anything else fails the scope check. Ask instead.",
        )

    def test_the_section_stays_parseable_for_verify_task(self) -> None:
        # verify_task.parse_brief reads backticked paths in the bullets of
        # `## Files you own`; mirror its rule on what brief.py wrote.
        built, _ = brief.build("T920", self.TASK, self.cfg)
        body = Placeholders.section_body(built, "## Files you own")
        bullets = [line[2:] for line in body.splitlines() if line.startswith("- ")]
        import re

        owned = [span for bullet in bullets for span in re.findall(r"`([^`]*)`", bullet)]
        self.assertEqual(
            owned,
            ["game/src/combat.gd", "game/src/foe.gd", "game/src/hero.gd",
             "game/scenes/**", "game/src/extra.gd", "tasks/T920.md"],
        )

    def test_no_owned_list_leaves_one_placeholder_and_still_the_task_file(self) -> None:
        text = "# T921 — x\n\n## Task\n\nbase\n"
        built, _ = brief.build("T921", text, self.cfg)
        self.assertEqual(
            Placeholders.section_body(built, "## Files you own"),
            "<MANAGER: files you own>\n"
            "- `tasks/T921.md` (the completion record section only)\n"
            "Anything else fails the scope check. Ask instead.",
        )

    def test_acceptance_lists_the_gate_once_and_the_contract_command_not_again(self) -> None:
        built, _ = brief.build("T920", self.TASK, self.cfg)
        body = Placeholders.section_body(built, "## Acceptance — your stopping condition")
        self.assertEqual(body.splitlines()[0], "- gate parse: godot --headless --check-only")
        self.assertEqual(body.count("--check-only"), 1)

    def test_first_user_file_in_a_whole_brief(self) -> None:
        # The smallest valid settings file: a name and nothing else.
        tmp, cfg = make_project(BARE_TOML, units=(), instructions=())
        self.addCleanup(shutil.rmtree, tmp, True)
        built, document = brief.build("T1", "# T1 — x\n\n## Task\n\nbase\n", cfg)
        self.assertEqual(document["units"], [])
        self.assertIn('tasks/T1.md §"Task" (lines 3–5)', built)
        self.assertIn("- <MANAGER: acceptance commands>", built)
        self.assertNotIn("crates/", built)


class CopiedFromTheTask(unittest.TestCase):
    """Found on the first real project: facts the task file states must reach the brief."""

    TASK = (
        "# T930 \u00b7 a dotted title\n\n## Files you own\n- `a/b.gd`\n- `n.json`\n\n"
        "## Permissions\n- goldens: n.json\n\n## Exact contract\n1. It hits.\n\n"
        "```text\n## Out of scope\nnot this one\n```\n\n"
        "## Out of scope\n- The other file.\n\n## Notes\nnothing\n"
    )
    TOML = BARE_TOML + """
[[gate]]
name = "g"
run = "{python} tools/g.py {files}"
"""

    def setUp(self) -> None:
        tmp, cfg = make_project(self.TOML, units=())
        self.addCleanup(shutil.rmtree, tmp, True)
        self.cfg = cfg

    def test_title_scope_permissions_and_command(self) -> None:
        text, _ = brief.build("T930", self.TASK, self.cfg)
        self.assertTrue(text.startswith("# Brief \u2014 T930 \u00b7 a dotted title\n"))
        self.assertIn("## Out of scope\n- The other file.\n\n## Stop", text)
        self.assertIn("- gate g: python tools/g.py {files}", text)
        owned, _, goldens = verify_task.parse_brief(text)
        self.assertEqual(goldens, ["n.json"])
        self.assertIn("n.json", owned)

    def test_no_permissions_section_grants_nothing(self) -> None:
        task = self.TASK.replace("## Permissions\n- goldens: n.json\n\n", "")
        text, _ = brief.build("T930", task, self.cfg)
        self.assertNotIn("## Permissions", text)
        self.assertEqual(verify_task.parse_brief(text)[2], [])


class RelatedMemory(unittest.TestCase):
    def test_title_words_are_deduplicated_case_insensitively(self) -> None:
        text = "# T900 — Zebra zebra memory\n\n## Task\n\nbase task\n"
        captured: list[list[str]] = []
        tmp, cfg = make_project()
        self.addCleanup(shutil.rmtree, tmp, True)

        def fake_search(words, root):  # type: ignore[no-untyped-def]
            captured.append(list(words))
            return []

        with mock.patch.object(brief.recall, "search", side_effect=fake_search):
            brief.build("T900", text, cfg)
        self.assertEqual(captured[0], ["Zebra", "memory"])


class CliBehaviour(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = TempRepo()
        self.addCleanup(self.repo.close)
        self.fixture_text = FIXTURE.read_text(encoding="utf-8")
        self.repo.write_task("T900", self.fixture_text)

    def test_generates_a_brief(self) -> None:
        result = self.repo.run_brief("T900")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("# Brief — T900 · synthetic brief fixture"))
        self.assertIn('§"Re-contract — 2026-10-06 (UTC): the second contract"', result.stdout)
        self.assertIn("- gate fmt: cargo fmt --all -- --check", result.stdout)

    def test_read_first_names_no_project_tool(self) -> None:
        result = self.repo.run_brief("T900")
        read_first = result.stdout.split("## Read first", 1)[1].split("\n## ", 1)[0]
        self.assertNotIn("Atlas", read_first)
        self.assertIn("- AGENTS.md", read_first)
        self.assertNotIn("What the Atlas knows", result.stdout)

    def test_aw_repo_selects_the_project(self) -> None:
        other = TempRepo(BARE_TOML)
        self.addCleanup(other.close)
        other.write_task("T900", self.fixture_text)
        result = self.repo.run_brief("T900", env={"AW_REPO": str(other.root)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("gate fmt", result.stdout)  # the other project has no gates

    def test_no_settings_file_is_one_clear_message(self) -> None:
        (self.repo.root / "agent-workflow.toml").unlink()
        result = self.repo.run_brief("T900")
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("agent-workflow.toml", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_a_bad_settings_file_names_the_key(self) -> None:
        (self.repo.root / "agent-workflow.toml").write_text(
            BARE_TOML + "colour = 1\n", encoding="utf-8"
        )
        result = self.repo.run_brief("T900")
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("colour", result.stderr)

    def test_out_writes_the_file(self) -> None:
        target = self.repo.tmp / "out.md"
        result = self.repo.run_brief("T900", "--out", str(target))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertTrue(target.read_text(encoding="utf-8").startswith("# Brief — T900"))

    def test_missing_task_is_no_task_exit_two(self) -> None:
        result = self.repo.run_brief("T999")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("no-task", result.stdout)

    def test_json_shape(self) -> None:
        result = self.repo.run_brief("T900", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        document = json.loads(result.stdout)
        self.assertEqual(document["tool"], "brief")
        self.assertEqual(document["version"], 1)
        self.assertEqual(document["task"], "T900")
        self.assertEqual(document["bytes_in"], len(self.fixture_text.encode("utf-8")))
        self.assertGreater(document["bytes_out"], 0)
        self.assertEqual(document["units"], ["demo"])
        by_heading = {section["heading"]: section for section in document["sections"]}
        for section in document["sections"]:
            self.assertEqual(set(section), {"heading", "start", "end", "kind", "current"})
            self.assertIn(section["kind"], ("contract", "history"))
            self.assertIsInstance(section["current"], bool)
            self.assertLessEqual(section["start"], section["end"])
        self.assertTrue(by_heading["Exact contract — 2026-10-05 (UTC)"]["kind"] == "contract")
        self.assertFalse(by_heading["Exact contract — 2026-10-05 (UTC)"]["current"])
        self.assertTrue(by_heading["Contract amendment — 2026-10-07 (UTC)"]["current"])
        self.assertEqual(by_heading["Agent log"]["kind"], "history")

    def test_json_missing_task(self) -> None:
        result = self.repo.run_brief("T999", "--json")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        document = json.loads(result.stdout)
        self.assertEqual(document["error"], "no-task")
        self.assertEqual(document["task"], "T999")


class SizeProperty(unittest.TestCase):
    """The large fixture is a real-world-sized task file."""

    def setUp(self) -> None:
        tmp, self.cfg = make_project()
        self.addCleanup(shutil.rmtree, tmp, True)
        # Retain the line ranges and size pressure without shipping a task log.
        lines = ["A sample requirement on the streaming buffer and its capacity."] * 2056
        lines[0] = "# T023b — synthetic buffer"
        lines[124] = "## Exact contract — 2026-10-05 (UTC)"
        lines[1401] = "## History"
        lines[1453] = "## Contract amendment — 2026-10-06 (UTC): stall cases on T023c windows"
        self.text = "\n".join(lines) + "\n"
        self.path = Path(tmp) / "T023b.md"
        self.path.write_bytes(self.text.encode("utf-8"))

    def test_brief_is_small_against_a_large_task_file(self) -> None:
        size = self.path.stat().st_size
        heads, sections, _ = brief.parse(self.text)
        current = brief.select_current(sections)
        interface = brief.build_interface(self.text, heads, current)
        built, document = brief.build("T023b", self.text, self.cfg)
        full = document["bytes_out"]
        skeleton = len(built.encode("utf-8")) - len(interface.encode("utf-8"))
        self.assertGreater(size, 40 * 1024)
        self.assertLess(skeleton, size / 4)
        self.assertLess(full, size / 4)

    def test_reference_matches_the_documented_example(self) -> None:
        built, document = brief.build("T023b", self.text, self.cfg)
        self.assertIn(
            'tasks/T023b.md §"Exact contract — 2026-10-05 (UTC)" (lines 125–1401)',
            built,
        )
        self.assertIn(
            'tasks/T023b.md §"Contract amendment — 2026-10-06 (UTC): stall cases on '
            'T023c windows" (lines 1454–2056)',
            built,
        )
        self.assertEqual(document["bytes_in"], self.path.stat().st_size)


class DecisionSectionsPinned(unittest.TestCase):
    """Pins the narrowed decision rule of A0-3b (manager's fixture headings)."""

    def test_contract_headings(self) -> None:
        for heading in ("Decision", "What must not change", "1. Decisions this contract makes"):
            self.assertEqual(brief.classify_heading(heading), "contract", heading)

    def test_history_headings(self) -> None:
        for heading in (
            "Decision already made",
            "Decision output",
            "Decision to make",
            "Decisions — 2026-10-04 (UTC)",
            "Decisions (D19–D26)",
            "Amendment decisions",
        ):
            self.assertEqual(brief.classify_heading(heading), "history", heading)




BASELINE_T901 = '# Brief \u2014 T901 \xb7 section stability\nRoute: <MANAGER: role> on <MANAGER: model> \xb7 Slot <MANAGER> \xb7 Branch task/T901-<MANAGER: slug> \xb7 Attempt 1\nContract: tasks/T901.md \xa7"Task" (lines 3\u20136) and tasks/T901.md \xa7"Interface" (lines 7\u201312) and tasks/T901.md \xa7"Behaviour" (lines 13\u201316) and tasks/T901.md \xa7"Test" (lines 17\u201322). The contract wins over this brief.\n\n## Goal\n<MANAGER: goal>\n\n## Files you own\n<MANAGER: files you own>\n- `tasks/T901.md` (the completion record section only)\nAnything else fails the scope check. Ask instead.\n\n## Read first, and nothing else unless you must\n- AGENTS.md\n- tasks/T901.md \xa7"Task" (lines 3\u20136)\n- tasks/T901.md \xa7"Interface" (lines 7\u201312)\n- tasks/T901.md \xa7"Behaviour" (lines 13\u201316)\n- tasks/T901.md \xa7"Test" (lines 17\u201322)\n\n## Interface\n\n```text\npub fn retained() -> i32 { 0 }\n```\n\n## Example to follow (follow-on tasks)\n<MANAGER: example to follow>\n\n## Related memory\nNone found.\n\n## Acceptance \u2014 your stopping condition\n- gate unit tests: python -m unittest\nPassing the tests that exist is not done. Done is the contract\'s Behaviour, with a\ntest for each numbered item.\n\n## Out of scope\n<MANAGER: out of scope>\n\n## Stop and report instead of working around if\nthe contract is ambiguous \xb7 a file outside Files you own is needed \xb7 a dependency is missing \xb7 a test would have to be weakened \xb7 an edit to a protected path (agent-workflow.toml).\n\n## Size budget\n<MANAGER: size budget>\n\n## Commit\n`git add` your files and commit once as `T901: <summary>`. Never push, merge,\nrebase or switch branches.\n\n## Report\nReply in this format, at most 40 lines:\nStatus: done | partial | blocked \xb7 Summary \xb7 Files changed \xb7 Acceptance (each command, its last line) \xb7\nContract coverage (each numbered Behaviour item and its test) \xb7 Readings (what the contract left open,\nand your answer) \xb7 Deviations from this brief \xb7 Issues hit \xb7 Questions for the manager.\n'


class WholeBrief(unittest.TestCase):
    def test_every_section_of_a_small_brief_is_pinned(self) -> None:
        text = textwrap.dedent(
            """\
            # T901 — section stability

            ## Task

            Sole unit: `demo`.

            ## Interface

            ```text
            pub fn retained() -> i32 { 0 }
            ```

            ## Behaviour

            - **B1** stays.

            ## Test

            ```text
            python -m unittest
            ```

            ## Agent log

            - none
            """
        )
        toml = BARE_TOML + '''
[[gate]]
name = "unit tests"
run = "python -m unittest"
'''
        tmp, cfg = make_project(toml, units=())
        self.addCleanup(shutil.rmtree, tmp, True)
        built, _ = brief.build("T901", text, cfg)
        self.assertEqual(built, BASELINE_T901)


if __name__ == "__main__":
    unittest.main()
