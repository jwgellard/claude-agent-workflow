#!/usr/bin/env python3
"""Planted-fault tests for scripts/verify_task.py and scripts/extras/rust_asserts.py.

Each test builds a throwaway git repository, plants an ``agent-workflow.toml``
and exactly one fault, runs the verifier as a real process, and inspects its
text or JSON output and exit code. The gates are small python commands (the
``gate.py`` stub below), so no test starts cargo, Godot or the network.
Two fixture projects, one Rust-like and one Godot-like, each pass and fail.
"""

from __future__ import annotations

import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
SCRIPT = SCRIPTS / "verify_task.py"
ASSERTS = SCRIPTS / "extras" / "rust_asserts.py"
sys.path.insert(0, str(SCRIPTS))

import verify_task as vt  # noqa: E402

CHECKS = ["scope", "gates", "doc-only", "protected", "goldens", "weakening", "forbid", "docsig"]
TODAY = "2026-10-16"

# The fake gate: `gate.py MODE ARGS...`.
GATE_PY = r'''
import subprocess, sys, time
mode, rest = sys.argv[1], sys.argv[2:]
if mode == "ok":
    sys.exit(0)
if mode == "fail":
    print("planted gate failure " + " ".join(rest[1:]))
    sys.exit(int(rest[0]))
if mode == "marker":      # marker FILE: record that the gate ran
    open(rest[0], "w", encoding="utf-8").write("ran")
    sys.exit(0)
if mode == "log":         # log FILE ARGS...: one line per run
    with open(rest[0], "a", encoding="utf-8") as handle:
        handle.write(" ".join(rest[1:]) + "\n")
    sys.exit(0)
if mode == "lines":       # lines N: N output lines, then fail
    for i in range(1, int(rest[0]) + 1):
        print(f"gate-line-{i}")
    sys.exit(1)
if mode == "grep":        # grep NEEDLE FILES...: fail when a file holds NEEDLE
    bad = [p for p in rest[1:] if rest[0] in open(p, encoding="utf-8", errors="replace").read()]
    for p in bad:
        print(f"{p}: found {rest[0]}")
    sys.exit(1 if bad else 0)
if mode == "unit":        # unit LOG NAME: fail when crates/NAME/FAIL exists
    import os
    with open(rest[0], "a", encoding="utf-8") as handle:
        handle.write(rest[1] + "\n")
    if os.path.exists(f"crates/{rest[1]}/FAIL"):
        print(f"unit {rest[1]} is broken")
        sys.exit(1)
    sys.exit(0)
if mode == "hang":        # hang MARKER: a child that would write MARKER in 3 s, then hang
    subprocess.Popen([sys.executable, "-c",
        "import time,sys; time.sleep(3); open(sys.argv[1],'w').write('x')", rest[0]])
    time.sleep(60)
'''

TOOL_BRIEF = """# Brief — TOOLS
Route: x
## Files you own
- `tools/**`
- `tasks/**`
## Out of scope
nothing
"""

BASIC_TEST = textwrap.dedent(
    """\
    #[test]
    fn a() { assert!(true); }

    #[test]
    fn b() { assert_eq!(1, 1); }
    """
)

BASE_FILES = {
    "Cargo.toml": "[workspace]\nmembers = []\n",
    "Cargo.lock": "# lock\n",
    "deny.toml": "[bans]\n",
    "rust-toolchain.toml": "[toolchain]\n",
    "crates/demo/src/lib.rs": "pub fn value() -> i32 { 1 }\n",
    "crates/demo/tests/basic.rs": BASIC_TEST,
    "crates/demo/goldens/out.golden": "gold\n",
    "crates/locked/src/lib.rs": "pub struct Contract;\n",
    "crates/godotty/src/lib.rs": "pub fn ok() {}\n",
    ".github/workflows/ci.yml": "name: ci\n",
    "docs/notes.md": "# Notes\n\nsome text\n",
}

DEFAULT_BRIEF = """# Brief — DEMO
Route: x
## Files you own
- `crates/demo/**`
- `crates/locked/**`
- `crates/godotty/**`
- `docs/**`
## Out of scope
nothing
"""


def brief_with(own: list[str] = (), perms: list[str] = (), base: str = DEFAULT_BRIEF) -> str:
    """*base* with extra owned paths and (protected:/goldens:) grants added."""
    text = base.replace("## Out of scope", "".join(f"- `{p}`\n" for p in own) + "## Out of scope")
    if "## Out of scope" not in base:
        text = base + "".join(f"- `{p}`\n" for p in own)
    if perms:
        text += "## Permissions\n" + "".join(f"- {p}\n" for p in perms)
    return text


def write_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def run_git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8"
    )
    if check and result.returncode != 0:
        raise AssertionError(f"git {args} failed: {result.stderr}")
    return result


def toml_gate(name: str, run: str, when: list[str] | None = None, timeout: int = 60,
              docs: bool = False) -> str:
    text = f"[[gate]]\nname = {json.dumps(name)}\nrun = {json.dumps(run)}\ntimeout = {timeout}\n"
    if when is not None:
        text += f"when = {json.dumps(when)}\n"
    if docs:
        text += "docs = true\n"
    return text


RUST_SETTINGS = """\
[project]
name = "demo"
main_branch = "master"

[slots]
build = [1, 2]
docs = [3, 4, 5, 6]

[units]
pattern = "crates/{{unit}}"

[protected]
files = ["Cargo.toml", "**/rust-toolchain.toml", "**/Cargo.lock", "**/deny.toml"]
dirs = ["crates/locked", ".github/workflows"]
goldens = ["**/goldens/**", "**/*.golden", "**/*.replay"]

[tests]
files = ["**/*.rs"]
case = '#\\s*\\[\\s*(?:\\w+\\s*::\\s*)*test\\b'
assert = '\\b(?:debug_assert\\w*|assert\\w*)\\s*!'
skip = '#\\s*\\[\\s*ignore\\b'

[[forbid]]
name = "unsafe"
pattern = '\\bunsafe\\b'
files = ["**/*.rs"]
except = ["crates/godotty/**"]

[[forbid]]
name = "todo"
pattern = 'todo!\\(|unimplemented!\\('
files = ["crates/*/src/**/*.rs"]
except = ["**/tests.rs"]

[checks]
docsig = {docsig}
min_free_gb = {free}

{gates}
"""


_TEMPLATES: dict[int, tuple[Path, str]] = {}
_TEMPLATE_ROOT = Path(tempfile.mkdtemp(prefix="verify_task_tpl_"))
atexit.register(shutil.rmtree, _TEMPLATE_ROOT, True)


_TEMPLATE_LOCK = threading.Lock()


def template_repo(files: dict[str, str]) -> tuple[Path, str]:
    """A committed repository of *files*, built once and copied per test (git is slow
    on Windows). The settings file is untracked-and-excluded, so it never counts as a
    change; a test that needs it tracked calls ``track_settings``."""
    key = id(files)
    with _TEMPLATE_LOCK:
        return _template_repo(key, files)


def _template_repo(key: int, files: dict[str, str]) -> tuple[Path, str]:
    if key not in _TEMPLATES:
        repo = _TEMPLATE_ROOT / f"t{len(_TEMPLATES)}"
        repo.mkdir()
        run_git(repo, "init", "-q")
        for path, content in files.items():
            write_file(repo / path, content)
        write_file(repo / ".git" / "info" / "exclude", "agent-workflow.toml\nBRIEF.md\n")
        run_git(repo, "add", "-A")
        run_git(repo, "-c", "user.name=T", "-c", "user.email=t@example.com",
                "commit", "-q", "-m", "base")
        _TEMPLATES[key] = (repo, run_git(repo, "rev-parse", "HEAD").stdout.strip())
    return _TEMPLATES[key]


class VerifyCase(unittest.TestCase):
    """A temp git repo that is its own project root, plus helpers to run the tool."""

    SLOT_NAME = "slot"
    DOCSIG = False
    FILES = BASE_FILES
    BRIEF = DEFAULT_BRIEF

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="verify_task_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.tmp / self.SLOT_NAME
        self.stub = self.tmp / "gate.py"
        self.stub.write_text(GATE_PY, encoding="utf-8")
        template, self.base = template_repo(self.FILES)
        shutil.copytree(template, self.repo)
        write_file(self.repo / "agent-workflow.toml", self.settings(self.gates()))
        self.write_brief(self.BRIEF)

    # -- settings ------------------------------------------------------

    def cmd(self, *args: str) -> str:
        """A gate command line running the stub: {python} "<stub>" ARGS."""
        return " ".join(['{python}', f'"{self.stub.as_posix()}"', *args])

    def gates(self) -> list[str]:
        return [toml_gate("gate", self.cmd("ok"))]

    def settings(self, gates: list[str], free: int = 0) -> str:
        return RUST_SETTINGS.format(
            docsig="true" if self.DOCSIG else "false", free=free, gates="\n".join(gates)
        )

    def reconfigure(self, gates: list[str], free: int = 0) -> None:
        """Replace the project's settings (the file is excluded, so not a change)."""
        write_file(self.repo / "agent-workflow.toml", self.settings(gates, free))

    def track_settings(self) -> None:
        """Commit the settings into the base, so that editing them is a change."""
        self.git("add", "-f", "agent-workflow.toml")
        self.commit("settings")
        self.base = self.git("rev-parse", "HEAD").stdout.strip()

    # -- plumbing ------------------------------------------------------

    def git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        return run_git(self.repo, *args, check=check)

    def commit(self, message: str) -> None:
        self.git(
            "-c", "user.name=T", "-c", "user.email=t@example.com",
            "commit", "-q", "-m", message,
        )

    def write_brief(self, text: str) -> None:
        (self.repo / "BRIEF.md").write_text(text, encoding="utf-8")

    def add(self, relative: str, content: str) -> None:
        write_file(self.repo / relative, content)

    def env(self, **overrides: str) -> dict[str, str]:
        env = os.environ.copy()
        env.pop("AW_REPO", None)
        env["AW_TODAY"] = TODAY
        env["PYTHONIOENCODING"] = "utf-8"
        env.update({key: str(value) for key, value in overrides.items()})
        return env

    def verify(
        self,
        *args: str,
        base: str | None = None,
        brief: Path | None = None,
        slot: Path | None = None,
        env_extra: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess:
        command = [
            sys.executable, str(SCRIPT), "A0-4",
            "--slot", str(slot or self.repo), "--base", base or self.base,
        ]
        if brief is not None:
            command += ["--brief", str(brief)]
        command += list(args)
        return subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8",
            env=self.env(**(env_extra or {})), timeout=90,
        )

    # -- assertions ----------------------------------------------------

    def check_lines(self, result: subprocess.CompletedProcess) -> tuple[str, list[str]]:
        lines = result.stdout.splitlines()
        self.assertTrue(lines, result.stdout)
        self.assertTrue(lines[0].startswith(("PASS", "FAIL", "ERROR")), lines[0])
        return lines[0], lines[1 : 1 + len(CHECKS)]

    def assert_only_failed(self, result: subprocess.CompletedProcess, target: str) -> None:
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        verdict, checks = self.check_lines(result)
        self.assertTrue(verdict.startswith("FAIL "), verdict)
        by_name = {line.split(": ", 1)[0]: line.split(": ", 1)[1] for line in checks}
        self.assertEqual(sorted(by_name), sorted(CHECKS), result.stdout)
        for name in CHECKS:
            if name == target:
                self.assertTrue(by_name[name].startswith("FAILED"), (name, result.stdout))
            else:
                self.assertTrue(by_name[name].startswith("ok"), (name, result.stdout))

    def failed_only(self, target: str, *args: str, env_extra: dict[str, str] | None = None) -> dict:
        """One --json run: exit 1, only *target* failed; returns that check."""
        result = self.verify("--json", *args, env_extra=env_extra)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        by_name = {c["name"]: c for c in json.loads(result.stdout)["checks"]}
        self.assertEqual(list(by_name), CHECKS)
        for name, check in by_name.items():
            self.assertEqual(check["status"], "failed" if name == target else "ok", (name, check))
        return by_name[target]

    def checks(self, *args: str, env_extra: dict[str, str] | None = None) -> dict[str, dict]:
        document = json.loads(self.verify("--json", *args, env_extra=env_extra).stdout)
        return {check["name"]: check for check in document["checks"]}

    def clean_change(self) -> None:
        self.add("crates/demo/src/clean.rs", "pub fn clean() -> i32 { 1 }\n")

    def marker_gate(self, name: str, **kwargs) -> tuple[str, Path]:
        """A gate that records that it ran, and its marker file."""
        marker = self.tmp / f"{name}.ran"
        return toml_gate(name, self.cmd("marker", f'"{marker.as_posix()}"'), **kwargs), marker


class CleanChange(VerifyCase):
    def test_clean_change_passes_every_check(self) -> None:
        self.clean_change()
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        _, checks = self.check_lines(result)
        self.assertEqual(len(checks), len(CHECKS), result.stdout)
        for line in checks:
            self.assertTrue(line.split(": ", 1)[1].startswith("ok"), result.stdout)

    def test_the_gates_line_names_each_gate_and_its_seconds(self) -> None:
        self.reconfigure([toml_gate("one", self.cmd("ok")), toml_gate("two", self.cmd("ok"))])
        self.clean_change()
        gates = self.checks()["gates"]
        self.assertEqual(gates["status"], "ok")
        self.assertRegex(gates["detail"], r"one ok \d+\.\ds; two ok \d+\.\ds")


class GateConfiguration(VerifyCase):
    """Decision 3: what the gates line says when nothing, or nothing relevant, ran."""

    def test_zero_gates_configured_is_visible_not_a_silent_ok(self) -> None:
        self.reconfigure([])
        self.clean_change()
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("gates: ok (no gates configured)", result.stdout)

    def test_no_gate_applies_to_the_change_says_so(self) -> None:
        self.reconfigure([toml_gate("rustonly", self.cmd("fail", "1"), when=["**/*.rs"])])
        self.add("docs/notes.md", "# Notes\n\nchanged\n")
        gates = self.checks()["gates"]
        self.assertEqual(gates["status"], "ok")
        self.assertIn("no gate applies", gates["detail"])
        self.assertIn("rustonly skipped (no matching file)", gates["detail"])

    def test_a_gate_runs_only_for_a_changed_file_that_still_exists(self) -> None:
        marker_gate, marker = self.marker_gate("md", when=["**/*.md"])
        self.reconfigure([marker_gate])
        (self.repo / "docs/notes.md").unlink()  # deleted: does not count
        self.add("docs/x.txt", "x\n")
        self.assertEqual(self.verify().returncode, 0)
        self.assertFalse(marker.exists())
        self.add("docs/y.md", "y\n")
        self.assertEqual(self.verify().returncode, 0)
        self.assertTrue(marker.exists())

    def test_every_failing_gate_is_reported_with_its_name_and_seconds(self) -> None:
        self.reconfigure([
            toml_gate("fmt", self.cmd("fail", "3", "fmt-says-no")),
            toml_gate("clippy", self.cmd("ok")),
            toml_gate("test", self.cmd("fail", "101", "test-says-no")),
        ])
        self.clean_change()
        result = self.verify("--full")
        self.assertEqual(result.returncode, 1, result.stdout)
        gates = self.checks()["gates"]
        self.assertEqual(gates["status"], "failed")
        self.assertRegex(gates["detail"], r"fmt FAILED exit 3 \d+\.\ds")
        self.assertRegex(gates["detail"], r"clippy ok \d+\.\ds")
        self.assertRegex(gates["detail"], r"test FAILED exit 101 \d+\.\ds")
        self.assertIn("fmt-says-no", result.stdout)
        self.assertIn("test-says-no", result.stdout)
        self.assertIn("[fmt] exit 3", result.stdout)

    def test_gates_run_in_the_slot_and_see_the_base(self) -> None:
        log = self.tmp / "cwd.log"
        script = self.tmp / "where.py"
        script.write_text(
            "import os,sys\nopen(sys.argv[1],'w').write(os.getcwd()+'\\n'+os.environ['AW_BASE'])\n",
            encoding="utf-8",
        )
        self.reconfigure([toml_gate(
            "where", f'{{python}} "{script.as_posix()}" "{log.as_posix()}"')])
        self.clean_change()
        self.assertEqual(self.verify().returncode, 0)
        cwd, base = log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(os.path.realpath(cwd), os.path.realpath(self.repo))
        self.assertEqual(base, self.base)


class Placeholders(VerifyCase):
    def run_logged(self, run_args: str, when: list[str] | None = None) -> list[str]:
        log = self.tmp / "runs.log"
        self.reconfigure([toml_gate("g", self.cmd("log", f'"{log.as_posix()}"', run_args), when)])
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def test_files_is_every_matching_existing_changed_file_as_separate_arguments(self) -> None:
        self.add("crates/demo/src/a.rs", "pub fn a() {}\n")
        self.add("crates/demo/src/b.rs", "pub fn b() {}\n")
        self.add("docs/x.md", "x\n")
        lines = self.run_logged("{files}", ["**/*.rs"])
        self.assertEqual(lines, ["crates/demo/src/a.rs crates/demo/src/b.rs"])

    def test_file_runs_once_per_matching_file(self) -> None:
        self.add("crates/demo/src/a.rs", "pub fn a() {}\n")
        self.add("crates/demo/src/b.rs", "pub fn b() {}\n")
        lines = self.run_logged("{file}", ["**/*.rs"])
        self.assertEqual(sorted(lines), ["crates/demo/src/a.rs", "crates/demo/src/b.rs"])

    def test_unit_runs_once_per_owned_unit(self) -> None:
        self.write_brief(DEFAULT_BRIEF.replace("- `crates/locked/**`\n", "- `crates/*/src/**`\n"))
        self.clean_change()
        lines = self.run_logged("{unit}")
        self.assertEqual(sorted(lines), ["demo", "godotty", "locked"])

    def test_unit_with_no_owned_unit_is_skipped_and_says_so(self) -> None:
        self.write_brief("# Brief\n## Files you own\n- `docs/**`\n")
        self.reconfigure([toml_gate("clippy", self.cmd("fail", "1", "{unit}"))])
        self.add("docs/x.md", "x\n")
        gates = self.checks()["gates"]
        self.assertEqual(gates["status"], "ok")
        self.assertIn("clippy skipped (no unit owned)", gates["detail"])

    def test_python_placeholder_is_this_interpreter(self) -> None:
        log = self.tmp / "py.log"
        script = self.tmp / "py.py"
        script.write_text(
            "import sys\nopen(sys.argv[1],'w').write(sys.executable)\n", encoding="utf-8")
        self.reconfigure([toml_gate("g", f'{{python}} "{script.as_posix()}" "{log.as_posix()}"')])
        self.clean_change()
        self.assertEqual(self.verify().returncode, 0)
        self.assertEqual(log.read_text(encoding="utf-8"), sys.executable)

    def test_the_scripts_placeholder_is_the_folder_of_the_verifier(self) -> None:
        self.reconfigure([toml_gate(
            "g", f'{{python}} -c "import os,sys; sys.exit(0 if os.path.isfile(sys.argv[1]) else 1)" '
                 f'"{{scripts}}/verify_task.py"')])
        self.clean_change()
        self.assertEqual(self.verify().returncode, 0)

    def test_files_inside_a_larger_argument_is_a_usage_error(self) -> None:
        self.reconfigure([toml_gate("g", self.cmd("ok", "x{files}"))])
        self.clean_change()
        result = self.verify()
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("whole argument", result.stdout)

    def test_unit_without_a_units_table_is_a_settings_error(self) -> None:
        text = self.settings([toml_gate("g", self.cmd("ok", "{unit}"))]).replace(
            '[units]\npattern = "crates/{unit}"\n', "")
        write_file(self.repo / "agent-workflow.toml", text)
        self.clean_change()
        result = self.verify()
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("gate[0].run", result.stdout)

    def test_split_command_keeps_backslash_paths_and_groups_quotes(self) -> None:
        self.assertEqual(
            vt.split_command('C:\\tools\\x.exe "a b" c\\d  \'e f\' ""'),
            ["C:\\tools\\x.exe", "a b", "c\\d", "e f", ""],
        )
        with self.assertRaises(vt.UsageError):
            vt.split_command('x "unbalanced')


class GateRunning(VerifyCase):
    def test_a_timeout_is_a_failure_that_says_so_and_kills_the_tree(self) -> None:
        marker = self.tmp / "child.ran"
        self.reconfigure([toml_gate(
            "slow", self.cmd("hang", f'"{marker.as_posix()}"'), timeout=1)])
        self.clean_change()
        started = time.monotonic()
        result = self.verify()
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("slow FAILED timed out after 1s", result.stdout)
        time.sleep(4)  # the child would have written its marker after 3 s
        self.assertFalse(marker.exists(), "the grandchild survived the timeout")

    def test_a_command_that_cannot_start_is_exit_two(self) -> None:
        self.reconfigure([toml_gate("g", "definitely-not-a-real-command-xyz")])
        self.clean_change()
        result = self.verify()
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertTrue(result.stdout.startswith("ERROR "), result.stdout)
        self.assertIn("cannot start", result.stdout)

    def test_an_unbalanced_quote_in_a_gate_is_exit_two(self) -> None:
        self.reconfigure([toml_gate("g", '{python} "unbalanced')])
        self.clean_change()
        self.assertEqual(self.verify().returncode, 2)

    def test_a_nearly_full_disk_is_exit_two_before_any_gate_runs(self) -> None:
        marker_gate, marker = self.marker_gate("g")
        self.reconfigure([marker_gate], free=100_000_000)
        self.clean_change()
        result = self.verify()
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("disk-full", result.stdout)
        self.assertIn("min_free_gb", result.stdout)
        self.assertFalse(marker.exists())

    def test_min_free_gb_zero_turns_the_disk_check_off(self) -> None:
        self.reconfigure([toml_gate("g", self.cmd("ok"))], free=0)
        self.clean_change()
        self.assertEqual(self.verify().returncode, 0)

    def test_output_is_captured_not_streamed(self) -> None:
        self.reconfigure([toml_gate("g", self.cmd("lines", "3"))])
        self.clean_change()
        result = self.verify()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout.count("gate-line-1"), 1, result.stdout)


class DocOnlySlots(VerifyCase):
    """Docs slots: only gates with docs = true run; code gates make doc-only fail."""

    SLOT_NAME = "slot-4"

    def setUp(self) -> None:
        super().setUp()
        self.build_gate, self.build_marker = self.marker_gate(
            "build", when=["**/*.rs", "**/Cargo.toml"])
        self.lint_gate, self.lint_marker = self.marker_gate("lint", docs=True)
        self.reconfigure([self.build_gate, self.lint_gate])

    def test_a_doc_change_passes_and_runs_only_the_docs_gates(self) -> None:
        self.add("docs/notes.md", "# Notes\n\n- 2026-10-16 (UTC) · test agent + doc-only · signed\n")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.build_marker.exists(), result.stdout)
        self.assertTrue(self.lint_marker.exists(), result.stdout)
        checks = self.checks()
        self.assertEqual(checks["gates"]["status"], "ok", result.stdout)
        self.assertIn("build skipped (doc-only slot)", checks["gates"]["detail"])
        self.assertEqual(checks["doc-only"]["status"], "ok", result.stdout)

    def test_a_code_change_fails_doc_only_without_running_the_code_gate(self) -> None:
        self.clean_change()
        result = self.verify()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertFalse(self.build_marker.exists(), result.stdout)
        checks = self.checks()
        self.assertEqual(checks["doc-only"]["status"], "failed", result.stdout)
        self.assertIn("code: crates/demo/src/clean.rs", checks["doc-only"]["output"])

    def test_a_manifest_change_fails_doc_only(self) -> None:
        self.add("Cargo.toml", "[workspace]\nmembers = ['demo']\n")
        result = self.verify()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Cargo.toml", result.stdout.split("doc-only: ", 1)[1])

    def test_a_gate_without_when_never_makes_doc_only_fail(self) -> None:
        self.reconfigure([toml_gate("import", self.cmd("ok"))])
        self.add("docs/x.md", "x\n")
        self.assertEqual(self.verify().returncode, 0)

    def test_doc_only_is_skippable_like_the_other_checks(self) -> None:
        self.clean_change()
        result = self.verify("--skip", "doc-only")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("doc-only: skipped", result.stdout)

    def test_a_docs_gate_runs_for_a_matching_change(self) -> None:
        marker_gate, marker = self.marker_gate("tools", when=["tools/**"], docs=True)
        self.reconfigure([self.build_gate, marker_gate])
        self.write_brief(TOOL_BRIEF)
        self.add("tools/agents/x.py", "VALUE = 1\n")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(marker.exists(), result.stdout)
        self.assertFalse(self.build_marker.exists())

    def test_a_failing_docs_gate_fails_the_gates(self) -> None:
        self.reconfigure([toml_gate("tools", self.cmd("fail", "1"), when=["tools/**"], docs=True)])
        self.write_brief(TOOL_BRIEF)
        self.add("tools/agents/x.py", "VALUE = 1\n")
        self.assert_only_failed(self.verify(), "gates")

    def test_a_docs_gate_does_not_run_without_a_matching_change(self) -> None:
        marker_gate, marker = self.marker_gate("tools", when=["tools/**"], docs=True)
        self.reconfigure([marker_gate])
        self.write_brief(TOOL_BRIEF)
        self.add("tasks/x.md", "# Task\n")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(marker.exists())
        self.assertIn("tools skipped (no matching file)", self.checks()["gates"]["detail"])


class RouteDocOnlySlot(VerifyCase):
    """A slot whose brief says `doc-only` is doc-only whatever it is called."""

    SLOT_NAME = "slot-1"

    def test_the_route_line_makes_a_slot_doc_only(self) -> None:
        build_gate, marker = self.marker_gate("build", when=["**/*.rs"])
        self.reconfigure([build_gate])
        self.write_brief(DEFAULT_BRIEF.replace("Route: x", "Route: doc-only"))
        self.add("docs/notes.md", "# Notes\n\nx\n")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(marker.exists(), result.stdout)
        self.assertIn("build skipped (doc-only slot)", result.stdout)
        self.clean_change()
        self.assert_only_failed(self.verify(), "doc-only")


class NonDocOnlySlot(VerifyCase):
    """Slot 1 is a build slot: its gates run."""

    SLOT_NAME = "slot-1"

    def test_slot_one_still_runs_the_gates(self) -> None:
        build_gate, marker = self.marker_gate("build", when=["**/*.rs"])
        self.reconfigure([build_gate])
        self.clean_change()
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(marker.exists(), result.stdout)
        self.assertIn("gates: ok", result.stdout)


class PlantedFaults(VerifyCase):
    DOCSIG = True

    def test_scope_fault(self) -> None:
        self.clean_change()
        self.add("outside/thing.txt", "x\n")
        self.assert_only_failed(self.verify(), "scope")

    def test_gates_fault(self) -> None:
        self.reconfigure([toml_gate("gate", self.cmd("fail", "1"))])
        self.clean_change()
        self.assert_only_failed(self.verify(), "gates")

    def test_protected_fault(self) -> None:
        self.clean_change()
        self.add("crates/locked/src/lib.rs", "pub struct Contract;\n// touched\n")
        self.assert_only_failed(self.verify(), "protected")

    def test_protected_file_glob_fault(self) -> None:
        self.write_brief(brief_with(["Cargo.lock"]))
        self.clean_change()
        self.add("Cargo.lock", "# lock changed\n")
        self.assert_only_failed(self.verify(), "protected")

    def test_the_settings_file_is_always_protected(self) -> None:
        self.track_settings()
        self.clean_change()
        self.add("agent-workflow.toml", self.settings([]))  # a worker drops the gates
        self.write_brief(brief_with(["agent-workflow.toml"]))
        result = self.verify("--json")
        checks = {c["name"]: c for c in json.loads(result.stdout)["checks"]}
        self.assertEqual(checks["protected"]["status"], "failed", result.stdout)
        self.assertIn("protected: agent-workflow.toml", checks["protected"]["output"])

    def test_goldens_fault(self) -> None:
        self.clean_change()
        self.add("crates/demo/goldens/out.golden", "gold2\n")
        self.assert_only_failed(self.verify(), "goldens")

    def test_weakening_fault_removed_test(self) -> None:
        self.clean_change()
        self.add("crates/demo/tests/basic.rs", "#[test]\nfn a() { assert!(true); }\n")
        self.assert_only_failed(self.verify(), "weakening")

    def test_weakening_fault_deleted_file(self) -> None:
        self.clean_change()
        (self.repo / "crates/demo/tests/basic.rs").unlink()
        self.assert_only_failed(self.verify(), "weakening")

    def test_weakening_fault_ignore_added(self) -> None:
        self.clean_change()
        self.add("crates/demo/tests/basic.rs", BASIC_TEST + "#[ignore]\nfn c() {}\n")
        self.assert_only_failed(self.verify(), "weakening")

    def test_weakening_fault_fewer_asserts(self) -> None:
        self.clean_change()
        self.add("crates/demo/tests/basic.rs", "#[test]\nfn a() { assert!(true); }\n#[test]\nfn b() {}\n")
        self.assert_only_failed(self.verify(), "weakening")

    def test_a_test_file_that_only_grows_is_not_weakened(self) -> None:
        self.add("crates/demo/tests/basic.rs", BASIC_TEST + "#[test]\nfn c() { assert!(true); }\n")
        self.assertEqual(self.verify().returncode, 0)

    def test_without_a_tests_table_weakening_says_so(self) -> None:
        text = self.settings([]).split("[tests]")[0] + "[checks]\nmin_free_gb = 0\n"
        write_file(self.repo / "agent-workflow.toml", text)
        (self.repo / "crates/demo/tests/basic.rs").unlink()
        weakening = self.checks()["weakening"]
        self.assertEqual(weakening["status"], "ok")
        self.assertIn("no [tests] configured", weakening["detail"])

    def test_forbid_unsafe_fault(self) -> None:
        self.clean_change()
        self.add("crates/demo/src/danger.rs", "pub unsafe fn danger() {}\n")
        out = self.failed_only("forbid")["output"]
        self.assertEqual(out, ["unsafe: crates/demo/src/danger.rs: pub unsafe fn danger() {}"])

    def test_forbid_only_looks_at_added_lines(self) -> None:
        self.add("crates/demo/src/old.rs", "pub unsafe fn old() {}\n")
        self.git("add", "-A")
        self.commit("legacy unsafe")
        self.base = self.git("rev-parse", "HEAD").stdout.strip()
        self.add("crates/demo/src/old.rs", "pub unsafe fn old() {}\npub fn new() {}\n")
        self.assertEqual(self.verify().returncode, 0)

    def test_forbid_except_globs_are_exempt(self) -> None:
        self.add("crates/godotty/src/ffi.rs", "pub unsafe fn ffi() {}\n")
        self.assertEqual(self.verify().returncode, 0)

    def test_forbid_todo_fault(self) -> None:
        self.clean_change()
        self.add("crates/demo/src/stub_body.rs", "pub fn stub() { todo!() }\n")
        self.assert_only_failed(self.verify(), "forbid")

    def test_forbid_files_globs_limit_where_a_pattern_applies(self) -> None:
        # a stub outside crates/*/src is not covered by the todo rule
        self.write_brief("# Brief\n## Files you own\n- `tools/agents/bakeoff/fixtures/**`\n")
        self.add("tools/agents/bakeoff/fixtures/x/src/lib.rs", "pub fn stub() { todo!() }\n")
        self.assertEqual(self.verify().returncode, 0)

    def test_forbid_in_an_owned_crate_still_fails(self) -> None:
        self.write_brief("# Brief\n## Files you own\n- `crates/x/**`\n")
        self.add("crates/x/src/lib.rs", "pub fn stub() { todo!() }\n")
        self.assert_only_failed(self.verify(), "forbid")

    def test_docsig_fault(self) -> None:
        self.clean_change()
        self.add("docs/notes.md", "# Notes\n\nchanged text\n")
        self.assert_only_failed(self.verify(), "docsig")


class Docsig(VerifyCase):
    def test_docsig_is_off_by_default_and_says_so(self) -> None:
        self.add("docs/notes.md", "# Notes\n\nunsigned change\n")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout)
        docsig = self.checks()["docsig"]
        self.assertEqual(docsig["status"], "ok")
        self.assertIn("docsig = false", docsig["detail"])

    def test_docsig_true_checks_unsigned_docs(self) -> None:
        self.DOCSIG = True
        self.reconfigure([toml_gate("gate", self.cmd("ok"))])
        self.add("docs/notes.md", "# Notes\n\nunsigned change\n")
        self.assertEqual(self.checks()["docsig"]["status"], "failed")


class DocsigOn(VerifyCase):
    DOCSIG = True

    def test_deleted_md_file_needs_no_signature(self) -> None:
        self.clean_change()
        (self.repo / "docs/notes.md").unlink()
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_a_matching_docsig_signature_passes(self) -> None:
        self.clean_change()
        self.add("docs/notes.md", "# Notes\n\n- 2026-10-16 (UTC) · test agent + x · signed now\n")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout)


class DocsigAgentLog(VerifyCase):
    """A0-15 (L8): docsig protects prior entries and catches edit debris."""

    DOCSIG = True
    PRIOR_ONE = "- 2026-10-15 (UTC) · old/one + A0-1 · first entry"
    PRIOR_TWO = "- 2026-10-15 (UTC) · old/two + A0-2 · second entry"
    TODAY_ENTRY = "- 2026-10-16 (UTC) · new/agent + A0-15 · today's entry"

    def setUp(self) -> None:
        super().setUp()
        self.write_log(self.PRIOR_ONE, self.PRIOR_TWO)
        self.git("add", "docs/notes.md")
        self.commit("agent log")
        self.base = self.git("rev-parse", "HEAD").stdout.strip()

    def write_log(self, *lines: str) -> None:
        body = "# Notes\n\n## Agent log\n\n" + "\n".join(lines) + "\n"
        self.add("docs/notes.md", body)

    def rewrite_base_log(self, *lines: str) -> None:
        self.write_log(*lines)
        self.git("add", "docs/notes.md")
        self.commit("agent log")
        self.base = self.git("rev-parse", "HEAD").stdout.strip()

    def docsig(self, result: subprocess.CompletedProcess) -> dict:
        document = json.loads(result.stdout)
        return next(c for c in document["checks"] if c["name"] == "docsig")

    def test_deleted_prior_entry_fails(self) -> None:
        self.write_log(self.PRIOR_ONE, self.TODAY_ENTRY)
        check = self.failed_only("docsig")
        self.assertIn(
            f'docs/notes.md: deleted agent-log line "{self.PRIOR_TWO[:60]}"', check["output"])

    def test_edited_prior_entry_counts_as_deleted(self) -> None:
        edited = self.PRIOR_TWO.replace("second entry", "second entry, edited")
        self.write_log(self.PRIOR_ONE, edited, self.TODAY_ENTRY)
        check = self.failed_only("docsig")
        self.assertIn(
            f'docs/notes.md: deleted agent-log line "{self.PRIOR_TWO[:60]}"', check["output"])

    def test_two_prior_entries_swapped_fails(self) -> None:
        self.write_log(self.PRIOR_TWO, self.PRIOR_ONE, self.TODAY_ENTRY)
        check = self.failed_only("docsig")
        self.assertIn("docs/notes.md: agent-log line moved", check["output"])

    def test_new_entry_inserted_between_prior_entries_passes(self) -> None:
        self.write_log(self.PRIOR_ONE, self.TODAY_ENTRY, self.PRIOR_TWO)
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_appended_entry_at_the_end_passes(self) -> None:
        self.write_log(self.PRIOR_ONE, self.PRIOR_TWO, self.TODAY_ENTRY)
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_new_file_with_entries_passes(self) -> None:
        self.add(
            "docs/fresh.md",
            "# Fresh\n\n## Agent log\n\n"
            "- 2026-10-16 (UTC) · new/agent + A0-15 · a new file's entry\n",
        )
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_mojibake_separator_in_a_new_entry_fails(self) -> None:
        self.write_log(
            self.PRIOR_ONE, self.PRIOR_TWO,
            "- 2026-10-16 (UTC) Â· new/agent + A0-15 Â· mojibake",
        )
        check = self.failed_only("docsig")
        self.assertIn("docs/notes.md:7 bad separator", check["output"])

    def test_each_other_bad_separator_in_a_new_entry_fails(self) -> None:
        corruptions = [
            "- 2026-10-16 (UTC) - new/agent + A0-15 - hyphen",
            "- 2026-10-16 (UTC) ? new/agent + A0-15 ? question",
            "- 2026-10-16 (UTC) � new/agent + A0-15 � replacement",
        ]
        for line in corruptions:
            with self.subTest(line=line):
                self.write_log(self.PRIOR_ONE, self.PRIOR_TWO, line)
                check = self.failed_only("docsig")
                self.assertIn("docs/notes.md:7 bad separator", check["output"])

    def test_unchanged_bad_separator_on_the_base_is_not_flagged(self) -> None:
        legacy = "- 2026-10-14 (UTC) Â· legacy + x Â· old mojibake"
        self.rewrite_base_log(self.PRIOR_ONE, legacy, self.PRIOR_TWO)
        self.write_log(self.PRIOR_ONE, legacy, self.PRIOR_TWO, self.TODAY_ENTRY)
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_trailing_eof_fails(self) -> None:
        self.write_log(self.PRIOR_ONE, self.PRIOR_TWO, self.TODAY_ENTRY, "EOF")
        check = self.failed_only("docsig")
        self.assertIn('docs/notes.md: trailing heredoc remnant "EOF"', check["output"])

    def test_trailing_eof_already_on_the_base_is_not_flagged(self) -> None:
        self.rewrite_base_log(self.PRIOR_ONE, self.PRIOR_TWO, "EOF")
        self.write_log(self.PRIOR_ONE, self.PRIOR_TWO, self.TODAY_ENTRY, "EOF")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_normal_file_ending_passes(self) -> None:
        self.write_log(self.PRIOR_ONE, self.PRIOR_TWO, self.TODAY_ENTRY, "", "Done.")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_details_cap_at_twenty_plus_tail(self) -> None:
        old = [f"- 2026-10-15 (UTC) · old/agent + A0-1 · entry {i}" for i in range(25)]
        self.rewrite_base_log(*old)
        self.write_log(self.TODAY_ENTRY)
        result = self.verify("--json")
        self.assertEqual(result.returncode, 1, result.stdout)
        check = self.docsig(result)
        self.assertEqual(len(check["output"]), 21, check["output"])
        self.assertEqual(check["output"][-1], "… and 5 more")


class Grants(VerifyCase):
    def test_protected_grant_lifts_the_check(self) -> None:
        self.write_brief(DEFAULT_BRIEF + "## Permissions\n- protected: `crates/locked/**`\n")
        self.clean_change()
        self.add("crates/locked/src/lib.rs", "pub struct Contract;\n// touched\n")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_goldens_grant_lifts_the_check(self) -> None:
        self.write_brief(DEFAULT_BRIEF + "## Permissions\n- goldens: `crates/demo/goldens/**`\n")
        self.clean_change()
        self.add("crates/demo/goldens/out.golden", "gold2\n")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_a_protected_grant_lifts_the_settings_file_too(self) -> None:
        self.track_settings()
        self.write_brief(brief_with(["agent-workflow.toml"], ["protected: `agent-workflow.toml`"]))
        self.add("agent-workflow.toml", self.settings([toml_gate("gate", self.cmd("ok"))]) + "\n# x\n")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout)


class BriefParsing(VerifyCase):
    def test_a_bullet_owns_every_backticked_path(self) -> None:
        self.write_brief(
            "# Brief\n## Files you own\n"
            "- `tools/tests/test_oc.py`, `tools/tests/fake_opencode.py`, "
            "and `tools/tests/fixtures/oc/**`\n"
        )
        self.add("tools/tests/test_oc.py", "# a\n")
        self.add("tools/tests/fake_opencode.py", "# b\n")
        self.add("tools/tests/fixtures/oc/case.txt", "c\n")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_a_bullet_with_two_backticked_paths_owns_both(self) -> None:
        self.write_brief(
            "# Brief\n## Files you own\n"
            "- `tools/tests/test_verify_task.py` and `tools/tests/fixtures/verify/**`\n"
        )
        self.add("tools/tests/test_verify_task.py", "# a\n")
        self.add("tools/tests/fixtures/verify/case.txt", "c\n")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_an_unbackticked_bullet_keeps_the_first_token_rule(self) -> None:
        self.write_brief(
            "# Brief\n## Files you own\n- tasks/T024.md: the completion record section only\n")
        self.add("tasks/T024.md", "# T024\n\n- 2026-10-16 (UTC) · test + x · signed now\n")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_colon_text_after_an_owned_path_is_ignored(self) -> None:
        self.write_brief(
            "# Brief\n## Files you own\n"
            "- `crates/demo/**`\n"
            "- `docs/notes.md`: the completion record section only\n"
        )
        self.clean_change()
        self.add("docs/notes.md", "# Notes\n\n- 2026-10-16 (UTC) · test agent + x · signed now\n")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_a_long_note_after_the_path_still_owns_it(self) -> None:
        self.write_brief(
            "# Brief\n## Files you own\n"
            "- `crates/demo/tests/a.rs` (new; the only file you create or change)\n"
        )
        self.add("crates/demo/tests/a.rs", BASIC_TEST)
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_a_note_inside_the_code_span_does_not_hide_the_path(self) -> None:
        self.write_brief(
            "# Brief\n## Files you own\n"
            "- `crates/demo/tests/a.rs (new; the only file you create or change)`\n"
        )
        self.add("crates/demo/tests/a.rs", BASIC_TEST)
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_a_full_stop_inside_the_span_does_not_alter_the_path(self) -> None:
        self.write_brief(
            "# Brief\n## Files you own\n"
            "- `crates/demo/tests/a.rs.` (new; the only file you create or change)\n"
        )
        self.add("crates/demo/tests/a.rs", BASIC_TEST)
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_the_long_note_bullet_owns_exactly_its_path(self) -> None:
        self.write_brief(
            "# Brief\n## Files you own\n"
            "- `crates/demo/tests/a.rs` (new; the only file you create or change)\n"
        )
        self.add("crates/demo/tests/a.rs", BASIC_TEST)
        self.add("crates/demo/tests/b.rs", BASIC_TEST)
        result = self.verify("--json")
        self.assertEqual(result.returncode, 1, result.stdout)
        document = json.loads(result.stdout)
        scope = next(c for c in document["checks"] if c["name"] == "scope")
        self.assertIn("unowned: crates/demo/tests/b.rs", scope["output"])
        self.assertNotIn("unowned: crates/demo/tests/a.rs", scope["output"])

    def test_two_backticked_paths_and_a_note_own_both(self) -> None:
        self.write_brief(
            "# Brief\n## Files you own\n"
            "- `crates/demo/tests/a.rs` and `crates/demo/tests/b.rs` "
            "(new; the only files you create or change)\n"
        )
        self.add("crates/demo/tests/a.rs", BASIC_TEST)
        self.add("crates/demo/tests/b.rs", BASIC_TEST)
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_prose_outside_the_backticks_is_never_owned(self) -> None:
        self.write_brief(
            "# Brief\n## Files you own\n"
            "- `crates/demo/tests/a.rs` (new; see and/or the notes beside it)\n"
        )
        self.add("crates/demo/tests/a.rs", BASIC_TEST)
        self.add("and/or", "not a path\n")
        result = self.verify()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("unowned: and/or", result.stdout)


class ChangeSet(VerifyCase):
    def test_committed_change_is_in_the_changed_set(self) -> None:
        self.clean_change()
        self.git("add", "-A")
        self.commit("change")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_staged_change_is_in_the_changed_set(self) -> None:
        self.clean_change()
        self.git("add", "crates/demo/src/clean.rs")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_base_ahead_of_head_does_not_report_base_commits(self) -> None:
        self.add("docs/notes.md", "# Notes\n\nbase-side change\n")
        self.git("add", "docs/notes.md")
        self.commit("base side")
        base_ahead = self.git("rev-parse", "HEAD").stdout.strip()
        self.git("reset", "--hard", "HEAD~1")
        self.clean_change()
        result = self.verify(base=base_ahead)
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_brief_md_is_never_a_changed_file(self) -> None:
        self.clean_change()
        result = self.verify("--json")
        document = json.loads(result.stdout)
        self.assertNotIn("BRIEF.md", [item["path"] for item in document["files"]])


class SkipAndJson(VerifyCase):
    def test_skip_reports_a_check_as_skipped(self) -> None:
        self.clean_change()
        self.add("outside/thing.txt", "x\n")
        result = self.verify("--skip", "scope")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("scope: skipped", result.stdout)

    def test_skip_gates_avoids_running_the_gate(self) -> None:
        self.reconfigure([toml_gate("gate", self.cmd("fail", "1"))])
        self.clean_change()
        result = self.verify("--skip", "gates")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("gates: skipped", result.stdout)

    def test_unknown_skip_name_is_exit_two(self) -> None:
        self.clean_change()
        result = self.verify("--skip", "bogus")
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertTrue(result.stdout.startswith("ERROR "), result.stdout)

    def test_the_removed_checks_are_no_longer_skip_names(self) -> None:
        for name in ("unsafe", "lints", "todo", "asserts"):
            with self.subTest(name=name):
                self.assertEqual(self.verify("--skip", name).returncode, 2)

    def test_json_is_one_valid_object(self) -> None:
        self.clean_change()
        result = self.verify("--json")
        self.assertEqual(result.returncode, 0, result.stdout)
        document = json.loads(result.stdout)
        self.assertEqual(set(document), {"tool", "version", "task", "verdict", "error", "checks", "files"})
        self.assertEqual(document["tool"], "verify_task")
        self.assertEqual(document["version"], 1)
        self.assertEqual(document["task"], "A0-4")
        self.assertEqual(document["verdict"], "PASS")
        self.assertIsNone(document["error"])
        self.assertEqual([c["name"] for c in document["checks"]], CHECKS)
        for check in document["checks"]:
            self.assertEqual(set(check), {"name", "status", "detail", "output"})
            self.assertEqual(check["status"], "ok")
            self.assertIsInstance(check["output"], list)
        changed = {item["path"]: item for item in document["files"]}
        self.assertIn("crates/demo/src/clean.rs", changed)
        self.assertEqual(changed["crates/demo/src/clean.rs"]["status"], "?")
        for item in document["files"]:
            self.assertIn(item["status"], ["A", "M", "D", "?"])
            self.assertIsInstance(item["added"], int)
            self.assertIsInstance(item["deleted"], int)

    def test_json_counts_committed_and_working_tree_lines(self) -> None:
        path = "crates/demo/src/clean.rs"
        self.add(path, "// one\n// two\n// three\n")
        self.git("add", path)
        self.commit("three lines")
        self.add(path, "// one\n// two\n// three\n// four\n")
        document = json.loads(self.verify("--json").stdout)
        changed = {item["path"]: item for item in document["files"]}[path]
        self.assertEqual((changed["added"], changed["deleted"]), (4, 0))

    def test_json_reports_a_failure(self) -> None:
        self.clean_change()
        self.add("outside/thing.txt", "x\n")
        result = self.verify("--json")
        self.assertEqual(result.returncode, 1, result.stdout)
        document = json.loads(result.stdout)
        self.assertEqual(document["verdict"], "FAIL")
        scope = next(c for c in document["checks"] if c["name"] == "scope")
        self.assertEqual(scope["status"], "failed")
        self.assertTrue(scope["output"])

    def test_json_reports_an_error(self) -> None:
        self.clean_change()
        result = self.verify("--json", "--base", "no-such-ref")
        self.assertEqual(result.returncode, 2, result.stdout)
        document = json.loads(result.stdout)
        self.assertEqual(document["verdict"], "ERROR")
        self.assertIsInstance(document["error"], str)


class OutputCap(VerifyCase):
    def test_caps_output_at_40_lines_unless_full(self) -> None:
        self.reconfigure([toml_gate("gate", self.cmd("lines", "50"))])
        self.clean_change()
        for index in range(1, 6):
            self.add(f"outside/x{index}.txt", "x\n")
            self.add(f"crates/demo/src/f{index}.rs", "pub unsafe fn f() { todo!() }\n")
        result = self.verify()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertLessEqual(len(result.stdout.splitlines()), 40)
        self.assertNotIn("gate-line-50", result.stdout)
        full = self.verify("--full")
        self.assertEqual(full.returncode, 1, full.stdout)
        self.assertGreater(len(full.stdout.splitlines()), 40)
        self.assertIn("gate-line-50", full.stdout)

    def test_per_check_cap_binds_before_the_total_cap(self) -> None:
        self.reconfigure([toml_gate("gate", self.cmd("lines", "30"))])
        self.clean_change()
        result = self.verify()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertLessEqual(len(result.stdout.splitlines()), 40)
        self.assertIn("gate-line-12", result.stdout)
        self.assertNotIn("gate-line-13", result.stdout)
        self.assertNotIn("gate-line-30", result.stdout)

    def test_several_failing_gates_each_keep_some_lines_under_the_cap(self) -> None:
        self.reconfigure([
            toml_gate("a", self.cmd("lines", "30")),
            toml_gate("b", self.cmd("lines", "30")),
        ])
        self.clean_change()
        result = self.verify()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("[a] exit 1", result.stdout)
        self.assertIn("[b] exit 1", result.stdout)
        self.assertLessEqual(len(result.stdout.splitlines()), 40)


class ErrorCases(VerifyCase):
    def assert_exit_two(self, result: subprocess.CompletedProcess) -> None:
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertTrue(result.stdout.startswith("ERROR "), result.stdout)

    def test_slot_is_not_a_worktree(self) -> None:
        plain = self.tmp / "plain"
        plain.mkdir()
        self.assert_exit_two(self.verify(slot=plain))

    def test_brief_missing(self) -> None:
        (self.repo / "BRIEF.md").unlink()
        self.assert_exit_two(self.verify())

    def test_brief_without_owned_bullets(self) -> None:
        self.write_brief("# Brief\n## Files you own\n\n## Out of scope\nnothing\n")
        self.assert_exit_two(self.verify())

    def test_unknown_base(self) -> None:
        self.clean_change()
        self.assert_exit_two(self.verify(base="no-such-ref"))

    def test_a_project_without_a_settings_file_is_one_clear_exit_two(self) -> None:
        (self.repo / "agent-workflow.toml").unlink()
        self.clean_change()
        result = self.verify()
        self.assert_exit_two(result)
        self.assertIn("agent-workflow.toml", result.stdout)

    def test_a_broken_settings_file_names_the_key(self) -> None:
        write_file(self.repo / "agent-workflow.toml", '[project]\nname = "x"\n[checks]\ndocsg = true\n')
        result = self.verify()
        self.assert_exit_two(result)
        self.assertIn("checks.docsg", result.stdout)

    def test_a_forbid_without_a_pattern_is_a_settings_error(self) -> None:
        write_file(self.repo / "agent-workflow.toml",
                   '[project]\nname = "x"\n[[forbid]]\nname = "n"\nfiles = ["*"]\n')
        result = self.verify()
        self.assert_exit_two(result)
        self.assertIn("forbid[0].pattern", result.stdout)


class SettingsComeFromTheProjectRoot(VerifyCase):
    """Decision 1: the slot's own copy of the settings is never trusted."""

    def make_project(self) -> tuple[Path, Path]:
        main = self.tmp / "proj"
        main.mkdir()
        self.main = main
        run_git(main, "init", "-q", "-b", "master")
        write_file(main / "agent-workflow.toml",
                   self.settings([toml_gate("strict", self.cmd("fail", "1"))]))
        write_file(main / "src/a.txt", "a\n")
        run_git(main, "add", "-A")
        run_git(main, "-c", "user.name=T", "-c", "user.email=t@e.com", "commit", "-q", "-m", "base")
        base = run_git(main, "rev-parse", "HEAD").stdout.strip()
        slot = self.tmp / "proj-slots" / "slot-1"
        run_git(main, "worktree", "add", "-q", "-b", "work", str(slot))
        (slot / "BRIEF.md").write_text(
            "# Brief\n## Files you own\n- `src/**`\n- `agent-workflow.toml`\n", encoding="utf-8")
        return slot, base

    def test_a_worker_cannot_loosen_its_own_gates(self) -> None:
        slot, base = self.make_project()
        write_file(slot / "agent-workflow.toml",
                   self.settings([toml_gate("strict", self.cmd("ok"))]))  # the loosened copy
        write_file(slot / "src/b.txt", "b\n")
        result = self.verify(slot=slot, base=base, env_extra={})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        checks = self.checks_of(result.stdout, slot, base)
        self.assertEqual(checks["gates"]["status"], "failed")  # the root's gate, not the copy
        self.assertIn("strict FAILED exit 1", checks["gates"]["detail"])
        self.assertEqual(checks["protected"]["status"], "failed")
        self.assertIn("protected: agent-workflow.toml", checks["protected"]["output"])

    def checks_of(self, _text: str, slot: Path, base: str) -> dict[str, dict]:
        out = self.verify("--json", slot=slot, base=base).stdout
        return {c["name"]: c for c in json.loads(out)["checks"]}

    def test_aw_repo_names_the_project_root(self) -> None:
        other = self.tmp / "elsewhere"
        write_file(other / "agent-workflow.toml",
                   self.settings([toml_gate("from-env", self.cmd("fail", "1"))]))
        self.clean_change()
        # this slot's own copy says ok; $AW_REPO says fail
        result = self.verify("--json", env_extra={"AW_REPO": str(other)})
        self.assertEqual(result.returncode, 1, result.stdout)
        gates = next(c for c in json.loads(result.stdout)["checks"] if c["name"] == "gates")
        self.assertIn("from-env FAILED", gates["detail"])

    def test_briefs_of_other_tasks_are_found_under_the_project_runs_folder(self) -> None:
        other = self.tmp / "elsewhere"
        write_file(other / "agent-workflow.toml", self.settings([]))
        write_file(other / ".agents/briefs/A0-4.md", DEFAULT_BRIEF)
        self.write_brief(OTHER_BRIEF)
        self.clean_change()
        result = self.verify(env_extra={"AW_REPO": str(other)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


OTHER_BRIEF = """# Brief — A0-9 · another task
Route: x
## Files you own
- `docs/other/**`
## Out of scope
nothing
"""


class ReusedSlotBrief(VerifyCase):
    """A0-3d: a slot's BRIEF.md for another task must not decide scope."""

    def filed(self, text: str | None) -> dict[str, str]:
        repo = self.tmp / "repo"
        write_file(repo / "agent-workflow.toml", self.settings([]))
        if text is not None:
            write_file(repo / ".agents" / "briefs" / "A0-4.md", text)
        return {"AW_REPO": str(repo)}

    def test_other_tasks_slot_brief_is_replaced_by_the_filed_brief(self) -> None:
        self.write_brief(OTHER_BRIEF)
        self.clean_change()
        result = self.verify(env_extra=self.filed(DEFAULT_BRIEF))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_other_tasks_slot_brief_without_a_filed_brief_is_no_brief(self) -> None:
        self.write_brief(OTHER_BRIEF)
        self.clean_change()
        result = self.verify(env_extra=self.filed(None))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertTrue(result.stdout.startswith("ERROR "), result.stdout)
        self.assertIn("no-brief", result.stdout)
        self.assertIn("BRIEF.md", result.stdout)
        self.assertIn("A0-4.md", result.stdout)

    def test_review_brief_header_is_read_too(self) -> None:
        self.write_brief(OTHER_BRIEF.replace("# Brief —", "# Review brief —"))
        self.clean_change()
        result = self.verify(env_extra=self.filed(None))
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("no-brief", result.stdout)

    def test_slot_brief_for_this_task_is_kept(self) -> None:
        self.write_brief(DEFAULT_BRIEF.replace("DEMO", "A0-4 ·"))
        self.clean_change()
        result = self.verify(env_extra=self.filed(None))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_explicit_brief_wins(self) -> None:
        self.write_brief(OTHER_BRIEF)
        explicit = self.tmp / "explicit.md"
        explicit.write_text(DEFAULT_BRIEF, encoding="utf-8")
        self.clean_change()
        result = self.verify(brief=explicit, env_extra=self.filed(None))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class DocsigDateRange(VerifyCase):
    """A0-3d: an entry written when the work began survives a UTC midnight."""

    DOCSIG = True

    def commit_on(self, day: str) -> None:
        stamp = f"{day}T12:00:00+00:00"
        self.git("add", "-A")
        subprocess.run(
            ["git", "-C", str(self.repo), "-c", "user.name=T",
             "-c", "user.email=t@example.com", "commit", "-q", "-m", "work"],
            check=True, capture_output=True,
            env={**os.environ, "GIT_COMMITTER_DATE": stamp, "GIT_AUTHOR_DATE": stamp},
        )

    def note(self, day: str) -> None:
        self.add("docs/notes.md", f"# Notes\n\n- {day} (UTC) · test agent + x · why\n")

    def test_entry_from_the_day_the_work_began_passes(self) -> None:
        self.note("2026-10-15")
        self.commit_on("2026-10-15")
        result = self.verify()  # AW_TODAY is 2026-10-16
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_entry_older_than_the_oldest_commit_fails_and_names_the_range(self) -> None:
        self.note("2026-10-14")
        self.commit_on("2026-10-15")
        result = self.verify()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("docsig: FAILED", result.stdout)
        self.assertIn("2026-10-15..2026-10-16", result.stdout)

    def test_entry_dated_after_today_fails(self) -> None:
        self.note("2026-10-17")
        self.commit_on("2026-10-15")
        self.assertEqual(self.verify().returncode, 1)

    def test_uncommitted_work_still_needs_todays_entry(self) -> None:
        self.note("2026-10-15")
        self.assertEqual(self.verify().returncode, 1)


# -- the two fixture projects ------------------------------------------------


class RustLikeProject(VerifyCase):
    """A Rust-shaped project: per-unit gates, a {files} gate, forbids, protected manifests."""

    SLOT_NAME = "slot-1"

    def gates(self) -> list[str]:
        self.unit_log = self.tmp / "units.log"
        return [
            toml_gate("fmt", self.cmd("grep", "MISFORMATTED", "{files}"), when=["**/*.rs"]),
            toml_gate("clippy", self.cmd("unit", f'"{self.unit_log.as_posix()}"', "{unit}"),
                      when=["**/*.rs", "**/Cargo.toml"]),
            toml_gate("asserts", f'{{python}} "{{scripts}}/extras/rust_asserts.py" {{files}}',
                      when=["**/*.rs"]),
            toml_gate("lint", self.cmd("ok"), docs=True),
        ]

    def setUp(self) -> None:
        super().setUp()
        self.write_brief(DEFAULT_BRIEF.replace("- `crates/locked/**`\n", ""))

    def test_a_good_change_passes_all_gates(self) -> None:
        self.add("crates/demo/src/clean.rs", "pub fn clean() -> i32 { 1 }\n")
        self.add("crates/demo/tests/new.rs", "#[test]\nfn t() { assert_eq!(1, 1); }\n")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.unit_log.read_text(encoding="utf-8").split(), ["demo", "godotty"])
        detail = self.checks()["gates"]["detail"]
        for name in ("fmt", "clippy\\[demo\\]", "clippy\\[godotty\\]", "asserts", "lint"):
            self.assertRegex(detail, name + r" ok \d+\.\ds")

    def test_one_broken_unit_fails_its_own_gate_run_only(self) -> None:
        self.add("crates/demo/src/clean.rs", "pub fn clean() -> i32 { 1 }\n")
        self.add("crates/godotty/FAIL", "x\n")
        result = self.verify()
        self.assertEqual(result.returncode, 1, result.stdout)
        detail = self.checks()["gates"]["detail"]
        self.assertRegex(detail, r"clippy\[demo\] ok")
        self.assertRegex(detail, r"clippy\[godotty\] FAILED exit 1")
        self.assertIn("unit godotty is broken", result.stdout)

    def test_a_bad_file_fails_the_files_gate_and_names_the_file(self) -> None:
        self.add("crates/demo/src/clean.rs", "pub fn clean() {} // MISFORMATTED\n")
        result = self.verify()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("crates/demo/src/clean.rs: found MISFORMATTED", result.stdout)
        self.assertIn("fmt FAILED", self.checks()["gates"]["detail"])

    def test_an_empty_test_fails_the_asserts_gate_through_the_real_script(self) -> None:
        self.add("crates/demo/tests/empty.rs", "#[test]\nfn t01() {}\n")
        result = self.verify()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("asserts FAILED exit 1", self.checks()["gates"]["detail"])
        self.assertIn("crates/demo/tests/empty.rs:2 t01", result.stdout)

    def test_several_faults_each_show_up_in_their_own_check(self) -> None:
        self.add("crates/demo/src/danger.rs", "pub unsafe fn danger() {}\n")
        self.add("Cargo.lock", "# changed\n")
        self.add("crates/demo/goldens/out.golden", "changed\n")
        self.add("outside.txt", "x\n")
        checks = self.checks()
        for name in ("scope", "protected", "goldens", "forbid"):
            self.assertEqual(checks[name]["status"], "failed", name)
        for name in ("doc-only", "weakening", "docsig"):
            self.assertEqual(checks[name]["status"], "ok", name)

    def test_the_same_change_in_a_docs_slot_runs_only_the_docs_gate(self) -> None:
        self.write_brief(DEFAULT_BRIEF.replace("Route: x", "Route: doc-only"))
        self.add("docs/notes.md", "# Notes\n\nmore\n")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout)
        detail = self.checks()["gates"]["detail"]
        self.assertIn("fmt skipped (doc-only slot)", detail)
        self.assertRegex(detail, r"lint ok")
        self.assertFalse(self.unit_log.exists())


GODOT_SETTINGS = """\
[project]
name = "samplegame"
main_branch = "master"

[slots]
build = [1]
docs = [2, 3]

[units]
pattern = "game/systems/{{unit}}"

[protected]
files = ["game/project.godot"]
dirs = ["game/addons"]
goldens = ["**/goldens/**"]

[tests]
files = ["**/test_*.gd"]
case = '^\\s*func test_'
assert = '\\bassert'

[[forbid]]
name = "debug-print"
pattern = '^\\s*print\\('
files = ["game/**/*.gd"]
except = ["game/tools/**"]

[checks]
min_free_gb = 0

{gates}
"""

GODOT_FILES = {
    "game/project.godot": "config_version=5\n",
    "game/addons/plug/plugin.cfg": "x\n",
    "game/systems/ai/brain.gd": "func think():\n\tpass\n",
    "game/systems/combat/hit.gd": "func hit():\n\tpass\n",
    "game/tests/test_hit.gd": "func test_hit():\n\tassert(true)\nfunc test_miss():\n\tassert(true)\n",
    "game/goldens/sim.txt": "sim 1\n",
    "docs/notes.md": "# Notes\n",
}

GODOT_BRIEF = """# Brief — G1
Route: x
## Files you own
- `game/systems/ai/**`
- `game/systems/combat/**`
- `game/tests/**`
- `docs/**`
"""


class GodotLikeProject(VerifyCase):
    """A Godot-shaped project: an always-on import gate, a {files} parse gate, a sim gate."""

    SLOT_NAME = "slot-1"
    FILES = GODOT_FILES
    BRIEF = GODOT_BRIEF

    def gates(self) -> list[str]:
        self.import_marker = self.tmp / "import.ran"
        return [
            toml_gate("import", self.cmd("marker", f'"{self.import_marker.as_posix()}"')),
            toml_gate("parse", self.cmd("grep", '"SYNTAX ERROR"', "{files}"), when=["**/*.gd"]),
            toml_gate("sim", self.cmd("grep", '"WRONG SIM"', "game/goldens/sim.txt"), when=["**/*.gd"]),
        ]

    def settings(self, gates: list[str], free: int = 0) -> str:
        return GODOT_SETTINGS.format(gates="\n".join(gates))

    def test_a_good_change_passes_and_the_always_gate_ran(self) -> None:
        self.add("game/systems/ai/brain.gd", "func think():\n\tvar x = 1\n")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.import_marker.exists())
        self.assertRegex(self.checks()["gates"]["detail"], r"parse ok.*sim ok")

    def test_a_docs_only_change_still_runs_the_always_gate_in_a_build_slot(self) -> None:
        self.add("docs/notes.md", "# Notes\n\nx\n")
        self.assertEqual(self.verify().returncode, 0)
        self.assertTrue(self.import_marker.exists())
        self.assertIn("parse skipped (no matching file)", self.checks()["gates"]["detail"])

    def test_a_parse_error_fails_the_parse_gate_and_names_the_file(self) -> None:
        self.add("game/systems/ai/brain.gd", "func think():\n\tSYNTAX ERROR\n")
        result = self.verify()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("game/systems/ai/brain.gd: found SYNTAX ERROR", result.stdout)
        self.assertRegex(self.checks()["gates"]["detail"], r"parse FAILED exit 1")

    def test_the_parse_gate_gets_every_changed_script_in_one_call(self) -> None:
        self.add("game/systems/ai/brain.gd", "func think():\n\tpass # edit\n")
        self.add("game/systems/combat/hit.gd", "func hit():\n\tSYNTAX ERROR\n")
        result = self.verify("--full")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("game/systems/combat/hit.gd: found SYNTAX ERROR", result.stdout)
        self.assertNotIn("brain.gd: found", result.stdout)

    def test_a_deleted_script_is_not_handed_to_the_gate(self) -> None:
        (self.repo / "game/systems/ai/brain.gd").unlink()
        self.assertEqual(self.verify().returncode, 0)
        self.assertIn("parse skipped (no matching file)", self.checks()["gates"]["detail"])

    def test_the_project_file_is_protected_until_granted(self) -> None:
        self.add("game/project.godot", "config_version=6\n")
        self.write_brief(brief_with(["game/project.godot"], base=GODOT_BRIEF))
        self.assert_only_failed(self.verify(), "protected")
        self.write_brief(brief_with(
            ["game/project.godot"], ["protected: `game/project.godot`"], GODOT_BRIEF))
        self.assertEqual(self.verify().returncode, 0)

    def test_a_protected_folder_covers_everything_under_it(self) -> None:
        self.add("game/addons/plug/plugin.cfg", "changed\n")
        self.write_brief(brief_with(["game/addons/**"], base=GODOT_BRIEF))
        self.assert_only_failed(self.verify(), "protected")

    def test_goldens_need_a_grant(self) -> None:
        self.add("game/goldens/sim.txt", "sim 2\n")
        self.write_brief(brief_with(["game/goldens/**"], base=GODOT_BRIEF))
        self.assert_only_failed(self.verify(), "goldens")

    def test_a_removed_test_function_is_weakening(self) -> None:
        self.add("game/tests/test_hit.gd", "func test_hit():\n\tassert(true)\n")
        self.assert_only_failed(self.verify(), "weakening")

    def test_a_removed_assert_is_weakening(self) -> None:
        self.add("game/tests/test_hit.gd",
                 "func test_hit():\n\tassert(true)\nfunc test_miss():\n\tpass\n")
        self.assert_only_failed(self.verify(), "weakening")

    def test_an_added_test_is_not_weakening(self) -> None:
        self.add("game/tests/test_hit.gd",
                 "func test_hit():\n\tassert(true)\nfunc test_miss():\n\tassert(true)\n"
                 "func test_new():\n\tassert(1 == 1)\n")
        self.assertEqual(self.verify().returncode, 0)

    def test_a_forbidden_debug_print_fails_but_tools_are_exempt(self) -> None:
        self.add("game/systems/ai/brain.gd", "func think():\n\tprint(1)\n")
        self.assert_only_failed(self.verify(), "forbid")
        self.git("checkout", "-q", "game/systems/ai/brain.gd")
        self.write_brief(brief_with(["game/tools/**"], base=GODOT_BRIEF))
        self.add("game/tools/sim.gd", "func run():\n\tprint(1)\n")
        self.assertEqual(self.verify().returncode, 0)

    def test_a_docs_slot_runs_no_gate_that_is_not_marked_for_docs(self) -> None:
        self.write_brief(GODOT_BRIEF.replace("Route: x", "Route: doc-only"))
        self.add("docs/notes.md", "# Notes\n\nx\n")
        self.assertEqual(self.verify().returncode, 0)
        self.assertFalse(self.import_marker.exists())
        self.add("game/systems/ai/brain.gd", "func think():\n\tpass # edit\n")
        self.assert_only_failed(self.verify(), "doc-only")


# -- the Rust-only asserts script ---------------------------------------------

sys.path.insert(0, str(SCRIPTS / "extras"))
import rust_asserts as ra  # noqa: E402


class _Result:
    def __init__(self, returncode: int, stdout: str) -> None:
        self.returncode, self.stdout, self.stderr = returncode, stdout, ""


class AssertsCase(unittest.TestCase):
    """The checks of rust_asserts.py in-process: `add` plants a new or changed file,
    `base_files` is what the base had; the CLI itself is tested in AssertsDetail."""

    def setUp(self) -> None:
        self.files: dict[str, str] = {}
        self.base_files: dict[str, str] = {}

    def add(self, relative: str, content: str) -> None:
        self.files[relative] = content

    def verify(self) -> _Result:
        found = []
        for path, text in sorted(self.files.items()):
            found += ra.failures_in(path, text, self.base_files.get(path))
        return _Result(1 if found else 0, "".join(f"{p}:{n} {name}\n" for p, n, name in found))

    def assert_only_failed(self, result: _Result, target: str) -> None:
        self.assertEqual(result.returncode, 1, result.stdout)


class AssertsScope(AssertsCase):
    """A0-14: only new/changed tests count, in tests dirs and cfg(test) mods."""

    def test_empty_stub_file_fails(self) -> None:
        self.add("crates/demo/tests/empty.rs", "#[test]\nfn t01() {}\n")
        self.assert_only_failed(self.verify(), "asserts")

    def test_comment_only_body_fails(self) -> None:
        self.add(
            "crates/demo/tests/comments.rs",
            "#[test]\nfn t01() {\n    // nothing here\n    /* nor here */\n}\n",
        )
        self.assert_only_failed(self.verify(), "asserts")

    def test_block_comment_hiding_assert_fails(self) -> None:
        self.add(
            "crates/demo/tests/hidden.rs",
            "#[test]\nfn t01() {\n    // assert_eq!(1, 1);\n}\n",
        )
        self.assert_only_failed(self.verify(), "asserts")

    def test_string_literal_does_not_count(self) -> None:
        self.add(
            "crates/demo/tests/strings.rs",
            '#[test]\nfn t01() {\n    let _ = "assert_eq!(1, 1)";\n}\n',
        )
        self.assert_only_failed(self.verify(), "asserts")

    def test_empty_should_panic_still_fails(self) -> None:
        self.add(
            "crates/demo/tests/panicky.rs",
            "#[test]\n#[should_panic]\nfn t01() {}\n",
        )
        self.assert_only_failed(self.verify(), "asserts")

    def test_plain_function_without_test_is_ignored(self) -> None:
        self.add("crates/demo/tests/helper.rs", "fn t01() {}\n")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_test_outside_cfg_test_is_ignored(self) -> None:
        self.add("crates/demo/src/loose.rs", "#[test]\nfn t01() {}\n")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_cfg_test_module_empty_stub_fails(self) -> None:
        self.add(
            "crates/demo/src/inside.rs",
            "#[cfg(test)]\nmod tests {\n    #[test]\n    fn t01() {}\n}\n",
        )
        self.assert_only_failed(self.verify(), "asserts")

    def test_tokio_test_empty_stub_fails(self) -> None:
        self.add(
            "crates/demo/tests/async_empty.rs",
            "#[tokio::test]\nasync fn t01() {}\n",
        )
        self.assert_only_failed(self.verify(), "asserts")

    def test_tokio_test_with_assert_passes(self) -> None:
        self.add(
            "crates/demo/tests/async_ok.rs",
            "#[tokio::test]\nasync fn t01() { assert!(true); }\n",
        )
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_proptest_empty_block_fails(self) -> None:
        self.add(
            "crates/demo/tests/prop_empty.rs",
            "proptest! {\n    #test\n    fn t01(a in 0..10u8) {}\n}\n",
        )
        self.assert_only_failed(self.verify(), "asserts")

    def test_proptest_with_prop_assert_passes(self) -> None:
        self.add(
            "crates/demo/tests/prop_ok.rs",
            "proptest! {\n"
            "    #test\n"
            "    fn t01(a in 0..10u8) { prop_assert!(a < 20); }\n"
            "}\n",
        )
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_unchanged_legacy_empty_test_is_not_flagged(self) -> None:
        legacy = "#[test]\nfn legacy_empty() {}\n"
        self.base_files["crates/demo/tests/legacy.rs"] = legacy
        self.add("crates/demo/tests/legacy.rs", legacy)
        self.add("crates/demo/src/clean.rs", "pub fn clean() -> i32 { 1 }\n")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class AssertsMarkers(AssertsCase):
    """A0-14: every passing marker in Behaviour 2 lets a new test through."""

    def plant(self, body: str, prefix: str = "#[test]\n") -> None:
        self.add("crates/demo/tests/markers.rs", f"{prefix}fn t01() {{ {body} }}\n")

    def assert_passes(self, result: subprocess.CompletedProcess) -> None:
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_assert_eq_passes(self) -> None:
        self.plant("assert_eq!(1, 1);")
        self.assert_passes(self.verify())

    def test_each_assert_macro_passes(self) -> None:
        bodies = [
            "assert!(true);",
            "assert_ne!(1, 2);",
            "assert_matches!(Some(1), Some(_));",
            "debug_assert!(true);",
        ]
        for index, body in enumerate(bodies):
            with self.subTest(body=body):
                path = f"crates/demo/tests/assert_{index}.rs"
                self.add(path, f"#[test]\nfn t{index:02d}() {{ {body} }}\n")
        self.assert_passes(self.verify())

    def test_panic_and_unreachable_pass(self) -> None:
        self.add("crates/demo/tests/panic.rs", "#[test]\nfn t01() { panic!(\"boom\"); }\n")
        self.add(
            "crates/demo/tests/unreach.rs",
            "#[test]\nfn t02(v: Option<i32>) { unreachable!(); }\n",
        )
        self.assert_passes(self.verify())

    def test_unwrap_err_and_expect_err_pass(self) -> None:
        self.add(
            "crates/demo/tests/errs.rs",
            "#[test]\nfn t01() { Err::<i32, _>(1).unwrap_err(); }\n"
            "#[test]\nfn t02() { Err::<i32, _>(1).expect_err(\"must fail\"); }\n",
        )
        self.assert_passes(self.verify())

    def test_should_panic_passes(self) -> None:
        self.plant('panic!("boom");', prefix="#[test]\n#[should_panic]\n")
        self.assert_passes(self.verify())

    def test_helper_prefix_calls_pass(self) -> None:
        self.add(
            "crates/demo/tests/helpers.rs",
            "#[test]\nfn t01() { assert_roundtrip(&v); }\n"
            "#[test]\nfn t02() { check_invariants(&v); }\n"
            "#[test]\nfn t03() { expect_valid(&v); }\n",
        )
        self.assert_passes(self.verify())


class AssertsHelpers(AssertsCase):
    """A0-14 attempt 2: calls to same-file helpers whose bodies assert pass."""

    def test_non_prefixed_helper_with_asserting_body_passes(self) -> None:
        self.add(
            "crates/demo/tests/local.rs",
            "fn rejects(input: &str) {\n"
            '    assert!(!input.is_empty(), "must fail to load");\n'
            "}\n"
            "#[test]\n"
            'fn t01() { rejects("bad"); }\n',
        )
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_bare_check_prefix_passes(self) -> None:
        self.add(
            "crates/demo/tests/bare.rs",
            "fn check(input: &str) {\n"
            '    assert!(!input.is_empty(), "bad input");\n'
            "}\n"
            "#[test]\n"
            'fn t01() { check("2d6"); }\n',
        )
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_transitive_helper_passes(self) -> None:
        self.add(
            "crates/demo/tests/transitive.rs",
            "fn inner(value: i32) {\n"
            "    assert!(value > 0);\n"
            "}\n"
            "fn outer(value: i32) {\n"
            "    inner(value);\n"
            "}\n"
            "#[test]\n"
            "fn t01() { outer(1); }\n",
        )
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_helper_cycle_terminates_and_passes(self) -> None:
        self.add(
            "crates/demo/tests/cycle.rs",
            "fn ping() { pong(); }\n"
            "fn pong() { ping(); assert!(true); }\n"
            "#[test]\n"
            "fn t01() { ping(); }\n",
        )
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_turbofish_helper_call_passes(self) -> None:
        self.add(
            "crates/demo/tests/turbo.rs",
            "#[test]\n"
            "fn t01() {\n"
            "    fn assert_send_sync<T: Send + Sync>() {}\n"
            "    assert_send_sync::<Vec<u8>>();\n"
            "}\n",
        )
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_non_asserting_helper_still_fails(self) -> None:
        self.add(
            "crates/demo/tests/noop.rs",
            "fn note(value: i32) -> i32 {\n"
            "    value + 1\n"
            "}\n"
            "#[test]\n"
            "fn t01() { let _ = note(1); }\n",
        )
        self.assert_only_failed(self.verify(), "asserts")

    def test_unwrap_on_result_passes(self) -> None:
        self.add(
            "crates/demo/tests/roundtrip.rs",
            "#[test]\n"
            "fn t01() {\n"
            "    let path = temp_path();\n"
            "    write_data(&path).unwrap();\n"
            "    verify_data(&path).unwrap();\n"
            "}\n",
        )
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class AssertsMacroRules(AssertsCase):
    """A0-14 attempt 2: a test inside a `macro_rules!` body is not checked."""

    def test_macro_generated_tests_pass(self) -> None:
        self.add(
            "crates/demo/tests/delegated.rs",
            "macro_rules! both_versions {\n"
            "    ($name:ident) => {\n"
            "        mod $name {\n"
            "            #[test]\n"
            "            fn v1() {\n"
            "                super::$name(super::V1);\n"
            "            }\n"
            "        }\n"
            "    };\n"
            "}\n",
        )
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class AssertsProptestProperty(AssertsCase):
    """A0-14 attempt 2: a proptest property fails only when empty."""

    def test_never_panics_property_without_assert_passes(self) -> None:
        self.add(
            "crates/demo/tests/property.rs",
            "proptest! {\n"
            "    #[test]\n"
            '    fn arbitrary_text_never_panics(text in ".{0,100}") {\n'
            "        let _ = text.parse::<u32>();\n"
            "    }\n"
            "}\n",
        )
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)




class AssertsDetail(VerifyCase):
    """The command line: files as arguments, the base from --base or $AW_BASE, capped output."""

    def run_script(self, files: list[str], *args: str, env: dict | None = None):
        return subprocess.run(
            [sys.executable, str(ASSERTS), *args, *files], cwd=self.repo, capture_output=True,
            text=True, encoding="utf-8", env=env or self.env(), timeout=60)

    def test_detail_names_path_line_and_fn(self) -> None:
        self.add(
            "crates/demo/tests/two.rs",
            "#[test]\nfn t01() {}\n#[test]\nfn t02() { assert!(true); }\n",
        )
        result = self.run_script(["crates/demo/tests/two.rs"], "--base", self.base)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("1 test(s) without assertion", result.stdout)
        self.assertIn("crates/demo/tests/two.rs:2 t01", result.stdout.splitlines())
        self.assertNotIn("t02", result.stdout)

    def test_detail_caps_at_twenty_plus_tail(self) -> None:
        stubs = "".join(f"#[test]\nfn t{i:02d}() {{}}\n" for i in range(21))
        self.add("crates/demo/tests/many.rs", stubs)
        result = self.run_script(["crates/demo/tests/many.rs"], "--base", self.base)
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 22, result.stdout)  # summary + 20 + tail
        self.assertEqual(lines[-1], "... and 1 more")

    def test_the_base_comes_from_aw_base_when_not_given(self) -> None:
        self.add("crates/demo/tests/legacy.rs", "#[test]\nfn legacy_empty() {}\n")
        self.git("add", "-A")
        self.commit("legacy")
        head = self.git("rev-parse", "HEAD").stdout.strip()
        self.add("crates/demo/tests/new.rs", "#[test]\nfn fresh() {}\n")
        files = ["crates/demo/tests/legacy.rs", "crates/demo/tests/new.rs"]
        result = subprocess.run(
            [sys.executable, str(ASSERTS), *files], cwd=self.repo, capture_output=True,
            text=True, encoding="utf-8", env={**os.environ, "AW_BASE": head})
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("new.rs:2 fresh", result.stdout)
        self.assertNotIn("legacy", result.stdout)
        without = subprocess.run(
            [sys.executable, str(ASSERTS), *files], cwd=self.repo, capture_output=True,
            text=True, encoding="utf-8", env={k: v for k, v in os.environ.items() if k != "AW_BASE"})
        self.assertIn("legacy.rs:2 legacy_empty", without.stdout)  # no base: every test is new


class _ParallelSuite(unittest.TestSuite):
    """Almost every test waits on git and python subprocesses, so the test classes run
    side by side (4 at a time); each test builds its own repository and shares nothing."""

    def run(self, result, debug=False):
        with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as pool:
            list(pool.map(lambda suite: suite.run(result), list(self)))
        return result


def load_tests(loader, tests, pattern):
    return _ParallelSuite(tests)


if __name__ == "__main__":
    unittest.main()
