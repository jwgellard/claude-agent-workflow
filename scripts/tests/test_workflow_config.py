#!/usr/bin/env python3
"""Tests for workflow_config.py: finding, reading and strictly checking
``agent-workflow.toml``, and the two example files that ship with it."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import workflow_config as wc  # noqa: E402

EXAMPLES = HERE.parent.parent / "examples"

MINIMAL = '[project]\nname = "p"\n'


class Planted(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wfc ")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("AW_REPO", None)

    def plant(self, text: str, folder: str = "proj") -> Path:
        root = self.tmp / folder
        root.mkdir(parents=True, exist_ok=True)
        (root / wc.CONFIG_NAME).write_text(text, encoding="utf-8")
        return root

    def load_text(self, text: str) -> wc.Config:
        return wc.load(self.plant(text))

    def assert_error(self, text: str, *needles: str) -> None:
        root = self.plant(text)
        with self.assertRaises(wc.ConfigError) as caught:
            wc.load(root)
        message = str(caught.exception)
        self.assertIn(wc.CONFIG_NAME, message)
        for needle in needles:
            self.assertIn(needle, message)


class Finding(Planted):
    def test_explicit_root_wins_over_environment_and_cwd(self) -> None:
        explicit = self.plant(MINIMAL, "explicit")
        other = self.plant(MINIMAL, "other")
        os.environ["AW_REPO"] = str(other)
        self.assertEqual(wc.resolve_root(explicit, start=other), explicit)

    def test_environment_wins_over_the_current_folder(self) -> None:
        env_root = self.plant(MINIMAL, "env")
        near = self.plant(MINIMAL, "near")
        os.environ["AW_REPO"] = str(env_root)
        self.assertEqual(wc.resolve_root(start=near), env_root)

    def test_nearest_parent_folder_is_found(self) -> None:
        outer = self.plant(MINIMAL, "outer")
        inner = self.plant(MINIMAL, "outer/inner")
        deep = inner / "a" / "b"
        deep.mkdir(parents=True)
        self.assertEqual(wc.resolve_root(start=deep), inner)
        self.assertEqual(wc.resolve_root(start=outer), outer)

    def test_a_file_path_starts_the_search_in_its_folder(self) -> None:
        root = self.plant(MINIMAL)
        (root / "x.txt").write_text("x", encoding="utf-8")
        self.assertEqual(wc.discover(root / "x.txt"), root)

    def test_explicit_root_without_the_file_is_an_error_not_a_fallthrough(self) -> None:
        near = self.plant(MINIMAL, "near")
        empty = self.tmp / "empty"
        empty.mkdir()
        with self.assertRaises(wc.ConfigError) as caught:
            wc.resolve_root(empty, start=near)
        self.assertIn(wc.CONFIG_NAME, str(caught.exception))

    def test_explicit_path_of_the_file_itself_is_accepted(self) -> None:
        root = self.plant(MINIMAL)
        self.assertEqual(wc.resolve_root(root / wc.CONFIG_NAME), root)

    def test_no_file_gives_one_clear_message_and_no_defaults(self) -> None:
        bare = self.tmp / "bare"
        bare.mkdir()
        with self.assertRaises(wc.ConfigError) as caught:
            wc.load(start=bare)
        self.assertIn("not found", str(caught.exception))
        self.assertIn(wc.CONFIG_NAME, str(caught.exception))
        self.assertIsNone(wc.load_if_present(bare))

    def test_load_if_present_still_raises_for_a_broken_file(self) -> None:
        root = self.plant("[project]\nname = 3\n")
        with self.assertRaises(wc.ConfigError):
            wc.load_if_present(root)

    def test_invalid_toml_names_the_file(self) -> None:
        self.assert_error("[project\nname = ", "not valid TOML")


class Defaults(Planted):
    def test_minimal_file_gets_the_documented_defaults(self) -> None:
        cfg = self.load_text(MINIMAL)
        self.assertEqual(cfg.name, "p")
        self.assertEqual(cfg.main_branch, "main")
        self.assertEqual(cfg.slots.dir, (cfg.root / "../p-slots").resolve())
        self.assertEqual((cfg.slots.build, cfg.slots.docs, cfg.slots.max_builds), ((1,), (), 1))
        self.assertEqual(cfg.slots.generated, ())
        self.assertEqual(cfg.paths.state, "docs/PROJECT_STATE.md")
        self.assertEqual(cfg.paths.backlog, "tasks/BACKLOG.md")
        self.assertEqual(cfg.paths.tasks, "tasks")
        self.assertEqual(cfg.paths.lessons, "docs/LESSONS.md")
        self.assertEqual(cfg.paths.runs, ".agents")
        self.assertEqual(cfg.paths.adr, "docs/adr")
        self.assertIsNone(cfg.units)
        self.assertEqual(cfg.protected, wc.Protected())
        self.assertEqual(cfg.tests, wc.Tests())
        self.assertEqual((cfg.gates, cfg.formats), ((), ()))

    def test_agent_names_are_name_dash_role(self) -> None:
        self.assertEqual(self.load_text(MINIMAL).agent("review"), "p-review")

    def test_path_helper_joins_to_the_root(self) -> None:
        cfg = self.load_text(MINIMAL)
        self.assertEqual(cfg.path(cfg.paths.state), cfg.root / "docs" / "PROJECT_STATE.md")


class WholeFormat(Planted):
    FULL = """\
[project]
name = "samplegame"
main_branch = "master"

[slots]
dir = "../samplegame-slots"
build = [1]
docs = [2, 3]
max_builds = 2
generated = ["game/.godot", "out/"]

[paths]
state = "S.md"
backlog = "B.md"
tasks = "t"
lessons = "L.md"
runs = "r"
adr = "a"

[units]
pattern = "crates/{unit}"

[protected]
files = ["a.toml"]
dirs = ["x/y/"]
goldens = ["**/g/**"]

[tests]
files = ["**/test_*.gd"]
case = '^\\s*func test_'
assert = '\\bassert'
skip = ''

[[gate]]
name = "parse"
run = "tool {files}"
when = ["**/*.gd"]
timeout = 60
docs = true

[[gate]]
name = "second"
run = "tool2"

[[format]]
files = ["**/*.gd"]
run = "fmt {file}"

[[forbid]]
name = "todo"
pattern = 'TODO\\('
files = ["**/*.gd"]
except = ["tools/**"]

[[forbid]]
name = "plain"
pattern = 'x'
files = ["a"]

[checks]
docsig = true
min_free_gb = 5
"""

    def test_every_part_is_read(self) -> None:
        cfg = self.load_text(self.FULL)
        self.assertEqual((cfg.name, cfg.main_branch), ("samplegame", "master"))
        self.assertEqual(cfg.slots.dir, (cfg.root / "../samplegame-slots").resolve())
        self.assertEqual((cfg.slots.build, cfg.slots.docs, cfg.slots.max_builds), ((1,), (2, 3), 2))
        self.assertEqual(cfg.slots.generated, ("game/.godot/", "out/"))
        self.assertEqual(
            (cfg.paths.state, cfg.paths.backlog, cfg.paths.tasks, cfg.paths.lessons,
             cfg.paths.runs, cfg.paths.adr),
            ("S.md", "B.md", "t", "L.md", "r", "a"),
        )
        self.assertEqual(cfg.units, "crates/{unit}")
        self.assertEqual(cfg.protected, wc.Protected(("a.toml",), ("x/y",), ("**/g/**",)))
        self.assertEqual(cfg.tests.files, ("**/test_*.gd",))
        self.assertIsNotNone(cfg.tests.case.search("  func test_a():"))
        self.assertIsNotNone(cfg.tests.assert_.search("assert x"))
        self.assertIsNone(cfg.tests.skip, "an empty pattern means none")
        self.assertEqual(
            cfg.gates,
            (
                wc.Gate("parse", "tool {files}", ("**/*.gd",), 60, True),
                wc.Gate("second", "tool2", None, 300, False),
            ),
        )
        self.assertEqual(cfg.formats, (wc.Format(("**/*.gd",), "fmt {file}"),))
        self.assertEqual([f.name for f in cfg.forbids], ["todo", "plain"])
        self.assertIsNotNone(cfg.forbids[0].pattern.search("TODO(x)"))
        self.assertEqual((cfg.forbids[0].files, cfg.forbids[0].except_), (("**/*.gd",), ("tools/**",)))
        self.assertEqual(cfg.forbids[1].except_, ())
        self.assertEqual(cfg.checks, wc.Checks(docsig=True, min_free_gb=5))

    def test_checks_and_forbid_default_to_off_and_three_gigabytes(self) -> None:
        cfg = self.load_text(MINIMAL)
        self.assertEqual(cfg.forbids, ())
        self.assertEqual(cfg.checks, wc.Checks(docsig=False, min_free_gb=3))


class Strictness(Planted):
    def test_unknown_top_level_key(self) -> None:
        self.assert_error(MINIMAL + "\n[bogus]\nx = 1\n", "bogus", "unknown key")

    def test_unknown_key_in_a_table_names_it(self) -> None:
        self.assert_error(MINIMAL + "\n[slots]\nbuilds = [1]\n", "slots.builds", "unknown key")
        self.assert_error('[project]\nname = "p"\ncolour = "x"\n', "project.colour")
        self.assert_error(MINIMAL + "\n[paths]\nstat = 'x'\n", "paths.stat")
        self.assert_error(MINIMAL + "\n[protected]\nfile = []\n", "protected.file")
        self.assert_error(MINIMAL + "\n[tests]\nfile = []\n", "tests.file")
        self.assert_error(MINIMAL + "\n[units]\npattern = 'a/{unit}'\nx = 1\n", "units.x")

    def test_unknown_key_in_a_gate_and_a_format(self) -> None:
        self.assert_error(MINIMAL + '\n[[gate]]\nname = "g"\nrun = "r"\nwhen_ = []\n', "gate[0].when_")
        self.assert_error(MINIMAL + '\n[[format]]\nfiles = ["a"]\nrun = "r"\nx = 1\n', "format[0].x")

    def test_missing_project_table_and_name(self) -> None:
        self.assert_error('[slots]\nbuild = [1]\n', "project", "missing")
        self.assert_error("[project]\nmain_branch = 'm'\n", "project.name", "required")

    def test_forbid_and_checks_are_strict_too(self) -> None:
        good = '[[forbid]]\nname = "n"\npattern = "x"\nfiles = ["a"]\n'
        self.assert_error(MINIMAL + good + "colour = 1\n", "forbid[0].colour")
        self.assert_error(MINIMAL + good.replace('name = "n"\n', ""), "forbid[0].name", "required")
        self.assert_error(MINIMAL + good.replace('pattern = "x"\n', ""), "forbid[0].pattern", "required")
        self.assert_error(MINIMAL + good.replace('files = ["a"]', "files = []"), "forbid[0].files")
        self.assert_error(MINIMAL + good.replace('"x"', '""'), "forbid[0].pattern", "empty")
        self.assert_error(MINIMAL + good.replace('"x"', '"("'), "forbid[0].pattern", "regular expression")
        self.assert_error(MINIMAL + good + 'except = "a"\n', "forbid[0].except", "must be")
        self.assert_error("forbid = 3\n" + MINIMAL, "forbid", "must be")
        self.assert_error(MINIMAL + "\n[checks]\ndocsg = true\n", "checks.docsg", "unknown key")
        self.assert_error(MINIMAL + "\n[checks]\ndocsig = 1\n", "checks.docsig", "must be")
        self.assert_error(MINIMAL + "\n[checks]\nmin_free_gb = '3'\n", "checks.min_free_gb", "must be")
        self.assert_error(MINIMAL + "\n[checks]\nmin_free_gb = -1\n", "checks.min_free_gb", "negative")

    def test_a_gate_may_only_use_unit_when_units_are_configured(self) -> None:
        self.assert_error(MINIMAL + '\n[[gate]]\nname = "g"\nrun = "t {unit}"\n',
                          "gate[0].run", "{unit}", "[units]")
        self.load_text(MINIMAL + '\n[units]\npattern = "a/{unit}"\n[[gate]]\nname = "g"\nrun = "t {unit}"\n')

    def test_missing_required_gate_and_format_keys(self) -> None:
        self.assert_error(MINIMAL + '\n[[gate]]\nname = "g"\n', "gate[0].run", "required")
        self.assert_error(MINIMAL + '\n[[gate]]\nrun = "r"\n', "gate[0].name", "required")
        self.assert_error(MINIMAL + '\n[[format]]\nrun = "r"\n', "format[0].files", "required")
        self.assert_error(MINIMAL + "\n[units]\n", "units.pattern", "required")

    def test_wrong_types(self) -> None:
        cases = [
            ('[project]\nname = 3\n', "project.name"),
            (MINIMAL + "\n[slots]\nbuild = 1\n", "slots.build"),
            (MINIMAL + '\n[slots]\nbuild = ["1"]\n', "slots.build"),
            (MINIMAL + "\n[slots]\nbuild = [true]\n", "slots.build"),
            (MINIMAL + "\n[slots]\nmax_builds = '1'\n", "slots.max_builds"),
            (MINIMAL + "\n[slots]\nmax_builds = true\n", "slots.max_builds"),
            (MINIMAL + "\n[paths]\nstate = 1\n", "paths.state"),
            (MINIMAL + "\n[protected]\nfiles = 'a'\n", "protected.files"),
            (MINIMAL + "\n[tests]\ncase = 5\n", "tests.case"),
            (MINIMAL + '\n[[gate]]\nname = "g"\nrun = "r"\ntimeout = "9"\n', "gate[0].timeout"),
            (MINIMAL + '\n[[gate]]\nname = "g"\nrun = "r"\ndocs = "yes"\n', "gate[0].docs"),
            (MINIMAL + '\n[[gate]]\nname = "g"\nrun = "r"\nwhen = "a"\n', "gate[0].when"),
            ("slots = 3\n" + MINIMAL, "slots"),
            ("gate = 3\n" + MINIMAL, "gate"),
            ("format = 3\n" + MINIMAL, "format"),
        ]
        for text, key in cases:
            with self.subTest(key=key, text=text):
                self.assert_error(text, key, "must be")

    def test_bad_regular_expressions(self) -> None:
        for key in ("case", "assert", "skip"):
            with self.subTest(key=key):
                self.assert_error(MINIMAL + f"\n[tests]\n{key} = '('\n", f"tests.{key}", "regular expression")

    def test_value_rules(self) -> None:
        self.assert_error("[project]\nname = 'a b'\n", "project.name")
        self.assert_error("[project]\nname = ''\n", "project.name")
        self.assert_error(MINIMAL + "\n[slots]\nbuild = [0]\n", "slots.build", "start at 1")
        self.assert_error(MINIMAL + "\n[slots]\nbuild = [1, 1]\n", "slots.build", "repeat")
        self.assert_error(MINIMAL + "\n[slots]\nbuild = [1]\ndocs = [1]\n", "slots.docs", "slot 1")
        self.assert_error(MINIMAL + "\n[slots]\nmax_builds = 0\n", "slots.max_builds")
        self.assert_error(MINIMAL + "\n[paths]\nstate = ''\n", "paths.state")
        self.assert_error(MINIMAL + f"\n[paths]\nstate = {str(Path(self.tmp).resolve().as_posix())!r}\n",
                          "paths.state", "relative")
        self.assert_error(MINIMAL + "\n[units]\npattern = 'crates'\n", "units.pattern", "{unit}")
        self.assert_error(MINIMAL + "\n[units]\npattern = '{unit}/{unit}'\n", "units.pattern")
        self.assert_error(MINIMAL + '\n[[gate]]\nname = "g"\nrun = " "\n', "gate[0].run")
        self.assert_error(MINIMAL + '\n[[gate]]\nname = "g"\nrun = "r"\ntimeout = 0\n', "gate[0].timeout")
        self.assert_error(MINIMAL + '\n[[gate]]\nname = "g"\nrun = "r"\n[[gate]]\nname = "g"\nrun = "r"\n',
                          "gate", "'g'")
        self.assert_error(MINIMAL + '\n[[format]]\nfiles = []\nrun = "r"\n', "format[0].files")

    def test_the_error_names_the_file_by_its_path(self) -> None:
        root = self.plant("[project]\nname = 3\n")
        with self.assertRaises(wc.ConfigError) as caught:
            wc.load(root)
        self.assertTrue(str(caught.exception).startswith(str(root / wc.CONFIG_NAME)))


class BriefSections(Planted):
    GOOD = '\n[[brief_section]]\nheading = "What we know"\nrun = "tool {task}"\n'

    def test_absent_by_default_and_read_in_order(self) -> None:
        self.assertEqual(self.load_text(MINIMAL).brief_sections, ())
        cfg = self.load_text(MINIMAL + self.GOOD + self.GOOD.replace("What we know", "## B") + "timeout = 5\n")
        self.assertEqual(cfg.brief_sections, (
            wc.BriefSection("What we know", "tool {task}", 60), wc.BriefSection("B", "tool {task}", 5)))

    def test_strict(self) -> None:
        self.assert_error(MINIMAL + self.GOOD + "colour = 1\n", "brief_section[0].colour")
        self.assert_error(MINIMAL + self.GOOD.replace('run = "tool {task}"', ""), "brief_section[0].run", "required")
        self.assert_error(MINIMAL + self.GOOD.replace("tool {task}", " "), "brief_section[0].run", "empty")
        self.assert_error(MINIMAL + self.GOOD.replace("What we know", " "), "brief_section[0].heading")
        self.assert_error(MINIMAL + self.GOOD + "timeout = 0\n", "brief_section[0].timeout")
        self.assert_error("brief_section = 3\n" + MINIMAL, "brief_section", "must be")


class Patterns(unittest.TestCase):
    def test_globs_are_anchored_at_the_root(self) -> None:
        self.assertTrue(wc.glob_match("Cargo.toml", "Cargo.toml"))
        self.assertFalse(wc.glob_match("Cargo.toml", "crates/a/Cargo.toml"))
        self.assertTrue(wc.glob_match("**/Cargo.toml", "Cargo.toml"))
        self.assertTrue(wc.glob_match("**/Cargo.toml", "crates/a/Cargo.toml"))
        self.assertFalse(wc.glob_match("**/Cargo.toml", "crates/a/Cargo.toml.bak"))

    def test_star_stays_inside_one_folder_name(self) -> None:
        self.assertTrue(wc.glob_match("src/*.rs", "src/a.rs"))
        self.assertFalse(wc.glob_match("src/*.rs", "src/b/a.rs"))
        self.assertTrue(wc.glob_match("**/*.golden", "a/b/c.golden"))
        self.assertTrue(wc.glob_match("a?c", "abc"))
        self.assertFalse(wc.glob_match("a?c", "a/c"))

    def test_double_star_tail_and_folder_segments(self) -> None:
        self.assertTrue(wc.glob_match("**/goldens/**", "assets/goldens/level.bin"))
        self.assertTrue(wc.glob_match("**/goldens/**", "goldens/x"))
        self.assertFalse(wc.glob_match("**/goldens/**", "named/goldens"))
        self.assertTrue(wc.glob_match("crates/x/**", "crates/x/a/b.rs"))

    def test_backslashes_and_regex_characters_are_literal(self) -> None:
        self.assertTrue(wc.glob_match("a.b+c", "a.b+c"))
        self.assertFalse(wc.glob_match("a.b+c", "axb+c"))
        self.assertTrue(wc.glob_match("src/*.gd", "src\\a.gd"))

    def test_any_glob_names_the_first_match(self) -> None:
        self.assertEqual(wc.any_glob(["*.a", "**/*.b"], "x/y.b"), "**/*.b")
        self.assertIsNone(wc.any_glob(["*.a"], "y.b"))

    def test_unit_pattern(self) -> None:
        rx = wc.unit_regex("crates/{unit}")
        self.assertEqual(rx.match("crates/net/src/lib.rs").group("unit"), "net")
        self.assertEqual(rx.match("crates/net").group("unit"), "net")
        self.assertIsNone(rx.match("other/net/src"))
        rx = wc.unit_regex("game/systems/{unit}/src")
        self.assertEqual(rx.match("game/systems/ai/src/a.gd").group("unit"), "ai")
        self.assertIsNone(rx.match("game/systems/ai/tests/a.gd"))


class Examples(unittest.TestCase):
    def test_both_examples_load(self) -> None:
        for name, project in (("crpg.toml", "crpg"), ("godot.toml", "samplegame")):
            with self.subTest(example=name):
                cfg = wc.load_file(EXAMPLES / name)
                self.assertEqual(cfg.name, project)
                self.assertTrue(cfg.gates)
                self.assertTrue(cfg.protected.files)
                self.assertIsNotNone(cfg.tests.case)
                self.assertIsNotNone(cfg.units)

    def test_the_example_settings_protect_what_the_old_rules_did(self) -> None:
        cfg = wc.load_file(EXAMPLES / "crpg.toml")
        for rel in ("Cargo.toml", "a/rust-toolchain.toml", "Cargo.lock", "x/deny.toml",
                    "x/goldens/a.bin", "t.golden", "r.replay"):
            with self.subTest(rel=rel):
                self.assertTrue(
                    wc.any_glob(cfg.protected.files + cfg.protected.goldens, rel), rel)
        self.assertIsNone(wc.any_glob(cfg.protected.files, "crates/core/Cargo.toml"))

    def test_the_rust_example_carries_the_old_unsafe_and_todo_checks_as_forbids(self) -> None:
        cfg = wc.load_file(EXAMPLES / "crpg.toml")
        rules = {f.name: f for f in cfg.forbids}
        self.assertEqual(set(rules), {"unsafe", "todo"})
        unsafe, todo = rules["unsafe"], rules["todo"]
        self.assertIsNotNone(unsafe.pattern.search("pub unsafe fn f() {}"))
        self.assertTrue(wc.any_glob(unsafe.files, "crates/a/src/lib.rs"))
        self.assertTrue(wc.any_glob(unsafe.except_, "crates/crpg-godot/src/lib.rs"))
        self.assertIsNotNone(todo.pattern.search("    todo!()"))
        self.assertIsNotNone(todo.pattern.search("unimplemented!(\"x\")"))
        self.assertTrue(wc.any_glob(todo.files, "crates/a/src/deep/mod.rs"))
        self.assertIsNone(wc.any_glob(todo.files, "tools/fixtures/x/src/lib.rs"))
        self.assertTrue(wc.any_glob(todo.except_, "crates/a/src/tests.rs"))

    def test_the_rust_example_runs_the_asserts_script_as_a_gate(self) -> None:
        cfg = wc.load_file(EXAMPLES / "crpg.toml")
        gate = next(g for g in cfg.gates if g.name == "asserts")
        self.assertIn("extras/rust_asserts.py", gate.run)
        self.assertIn("{files}", gate.run)
        self.assertTrue(cfg.checks.docsig)

    def test_the_example_with_the_most_in_it_has_a_gate_for_docs_slots(self) -> None:
        cfg = wc.load_file(EXAMPLES / "crpg.toml")
        self.assertTrue(any(g.docs for g in cfg.gates))
        self.assertTrue(any(not g.docs for g in cfg.gates))


if __name__ == "__main__":
    unittest.main()
