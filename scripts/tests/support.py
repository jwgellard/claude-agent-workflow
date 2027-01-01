"""Shared helpers for the tests: a settings file to plant in a throwaway project."""

from __future__ import annotations

from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent

# A Rust-style project, as the old hard-wired rules had it. The project is
# called "demo" so no test can pass by hard-wiring a project name.
DEMO_TOML = """\
[project]
name = "demo"
main_branch = "master"

[slots]
dir = "../demo-slots"
build = [1]
generated = [".atlas/", "target/"]

[paths]
lessons = "docs/agents/LESSONS.md"

[units]
pattern = "crates/{unit}"

[protected]
files = ["Cargo.toml", "**/rust-toolchain.toml", "**/Cargo.lock", "**/deny.toml"]
dirs = ["crates/crpg-contracts", ".github/workflows"]
goldens = ["**/goldens/**", "**/*.golden", "**/*.replay"]

[[format]]
files = ["**/*.rs"]
run = "rustfmt --edition 2021 {file}"
"""


def write_config(root: Path, text: str = DEMO_TOML) -> Path:
    """Plant ``agent-workflow.toml`` in *root* (created if needed)."""
    root.mkdir(parents=True, exist_ok=True)
    path = root / "agent-workflow.toml"
    path.write_text(text, encoding="utf-8")
    return path
