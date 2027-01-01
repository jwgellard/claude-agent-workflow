#!/usr/bin/env python3
"""Tests for extras/atlas_brief.py: the crpg Atlas pre-answers that used to live
in brief.py. Run with ``AW_ATLAS_PY=<path to that project's atlas.py>``; they
are skipped without it. The two cases that went through brief.py's command
line (the Atlas section in a built brief and ``atlas_lines`` in its JSON)
are gone with that wiring."""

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

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "extras"))
import atlas_brief  # noqa: E402
import brief  # noqa: E402


# The Atlas belongs to the project that builds it; point AW_ATLAS_PY at its
# atlas.py to run these tests (they are skipped otherwise).
ATLAS_PY = Path(os.environ["AW_ATLAS_PY"]) if os.environ.get("AW_ATLAS_PY") else None


def setUpModule() -> None:
    if ATLAS_PY is None or not ATLAS_PY.is_file():
        raise unittest.SkipTest("set AW_ATLAS_PY to a project's atlas.py to run these tests")


def _git_run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def _base_graph_nodes() -> list[dict]:
    lib = "crates/demo/src/lib.rs"
    other = "crates/demo/src/other.rs"

    def symbol(node_id: str, name: str, path: str, line: int) -> dict:
        return {
            "id": node_id,
            "kind": "symbol",
            "name": name,
            "qualified_name": f"demo::{name}",
            "path": path,
            "span": {"path": path, "start_line": line, "end_line": line + 1},
        }

    def module(name: str, path: str) -> dict:
        return {
            "id": f"module:{path}#{name}",
            "kind": "module",
            "name": name,
            "qualified_name": name,
            "path": path,
            "span": {"path": path, "start_line": 1, "end_line": 1},
        }

    def test_node(name: str) -> dict:
        return {
            "id": f"test:crates/demo/tests/demo_tests.rs#demo_tests::{name}",
            "kind": "test",
            "name": name,
            "qualified_name": f"demo_tests::{name}",
            "path": "crates/demo/tests/demo_tests.rs",
        }

    nodes = [
        symbol(f"symbol:{lib}#demo::DemoThing", "DemoThing", lib, 10),
        symbol(f"symbol:{other}#demo_other::DemoThing", "DemoThing", other, 7),
        symbol(f"symbol:{lib}#demo::DemoThingExtra", "DemoThingExtra", lib, 20),
        symbol(f"symbol:{other}#demo_other::OtherThing", "OtherThing", other, 30),
        symbol(f"symbol:{lib}#demo::Plain", "Plain", lib, 40),
        symbol(f"symbol:{lib}#demo::Popular", "Popular", lib, 50),
        module("demo_mod", lib),
        module("alpha", "crates/demo/src/alpha.rs"),
        module("beta", "crates/demo/src/beta.rs"),
        {
            "id": "crate:crates/demo/Cargo.toml#crpg-demo",
            "kind": "crate",
            "name": "crpg-demo",
            "path": "crates/demo/Cargo.toml",
        },
        {
            "id": "crate:crates/demo-other/Cargo.toml#crpg-other",
            "kind": "crate",
            "name": "crpg-other",
            "path": "crates/demo-other/Cargo.toml",
        },
        {"id": f"file:{lib}", "kind": "file", "name": "lib.rs", "path": lib},
        {"id": f"file:{other}", "kind": "file", "name": "other.rs", "path": other},
        test_node("t_one"),
        test_node("t_two"),
        {
            "id": "task:tasks/T999.md",
            "kind": "task",
            "name": "DemoThing",
            "path": "tasks/T999.md",
        },
        {
            "id": "document:docs/guide.md",
            "kind": "document",
            "name": "guide",
            "path": "docs/guide.md",
        },
    ]
    for index in range(4):
        nodes.append(symbol(f"symbol:{lib}#demo::many_{index + 1}", "Many", lib, 60 + index))
    for index in range(6):
        letter = "abcdef"[index]
        nodes.append(module(f"use_{letter}", f"crates/demo/src/use_{letter}.rs"))
    for index in range(5):
        letter = "abcde"[index]
        nodes.append(test_node(f"test_{letter}"))
    return nodes


def _base_graph_edges() -> list[dict]:
    lib = "crates/demo/src/lib.rs"
    edges: list[dict] = []

    def add(kind: str, source: str, target: str) -> None:
        edges.append(
            {
                "id": f"{kind}:{source}>{target}",
                "kind": kind,
                "from": source,
                "to": target,
            }
        )

    demo_thing = f"symbol:{lib}#demo::DemoThing"
    add("imports", "module:crates/demo/src/alpha.rs#alpha", demo_thing)
    add("imports", "module:crates/demo/src/beta.rs#beta", demo_thing)
    add("tested_by", demo_thing, "test:crates/demo/tests/demo_tests.rs#demo_tests::t_one")
    add("tested_by", demo_thing, "test:crates/demo/tests/demo_tests.rs#demo_tests::t_two")
    add(
        "depends_on",
        "crate:crates/demo-other/Cargo.toml#crpg-other",
        "crate:crates/demo/Cargo.toml#crpg-demo",
    )
    popular = f"symbol:{lib}#demo::Popular"
    for letter in "abcdef":
        add("imports", f"module:crates/demo/src/use_{letter}.rs#use_{letter}", popular)
    for letter in "abcde":
        add(
            "tested_by",
            popular,
            f"test:crates/demo/tests/demo_tests.rs#demo_tests::test_{letter}",
        )
    return edges


class AtlasRepo:
    """A throwaway git checkout with atlas.py and a small graph."""

    def __init__(self, stale: bool = False) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="brief_atlas_"))
        self.root = self.tmp / "repo"
        (self.root / "tools" / "crpg-atlas").mkdir(parents=True)
        shutil.copy(ATLAS_PY, self.root / "tools" / "crpg-atlas" / "atlas.py")
        (self.root / "crates" / "demo" / "src").mkdir(parents=True)
        (self.root / "crates" / "demo" / "src" / "lib.rs").write_text(
            "pub struct DemoThing;\n", encoding="utf-8"
        )
        (self.root / "crates" / "demo" / "src" / "other.rs").write_text(
            "pub struct OtherThing;\n", encoding="utf-8"
        )
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.first = self._commit("first", ["crates"])
        self.head = self.first
        if stale:
            lib = self.root / "crates" / "demo" / "src" / "lib.rs"
            lib.write_text("pub struct DemoThing;\n// second\n", encoding="utf-8")
            self._commit("second", ["crates/demo/src/lib.rs"])
            lib.write_text("pub struct DemoThing;\n// third\n", encoding="utf-8")
            self._commit("third", ["crates/demo/src/lib.rs"])
            self.head = self._git("rev-parse", "HEAD").stdout.strip()
        self.graph_path = self.root / ".atlas" / "graph.json"
        self.graph_path.parent.mkdir(parents=True, exist_ok=True)
        self.write_graph(self.first if stale else self.head)

    def close(self) -> None:
        shutil.rmtree(self.tmp, True)

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return _git_run(self.root, *args)

    def _commit(self, message: str, paths: list[str]) -> str:
        added = self._git("add", *paths)
        assert added.returncode == 0, added.stderr
        committed = self._git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-q",
            "-m",
            message,
        )
        assert committed.returncode == 0, committed.stderr
        return self._git("rev-parse", "HEAD").stdout.strip()

    def write_graph(
        self,
        commit: str,
        extra_nodes: list[dict] | None = None,
        extra_edges: list[dict] | None = None,
    ) -> None:
        graph = {
            "schema_version": "crpg-atlas-graph/0.2",
            "snapshot": {"commit": commit, "indexed_at": "2026-12-27T00:00:00Z"},
            "nodes": _base_graph_nodes() + list(extra_nodes or []),
            "edges": _base_graph_edges() + list(extra_edges or []),
        }
        self.graph_path.write_text(json.dumps(graph), encoding="utf-8")

    def write_task(self, task_id: str, text: str) -> Path:
        path = self.root / "tasks" / f"{task_id}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="")
        return path


class AtlasNames(unittest.TestCase):
    def test_sources_order_dedup_and_filter(self) -> None:
        text = textwrap.dedent(
            """\
            # T910 — extraction

            ## Task

            base

            ## Interface

            `KeepMe` `Type::method` `module::Short` `Vec` `u8` `bool` `Item` `KeepMe`.

            ```rust
            pub struct StructName { field: u64 }
            pub enum EnumName { A }
            pub fn function_name() -> Result<(), String> {}
            pub trait TraitName {}
            pub type AliasName = Option<Box<Vec<String>>>;
            pub const CONST_NAME: u32 = 1;
            mod module_name;
            struct struct-ignored {}
            ```

            ### 2. Files you own

            - `crates/demo/src/lib.rs` and `crates/demo/src/other.rs`
            - `tools-baseline.txt`
            - `world.areas`, `crpg-edit`, `--flag`

            ```
            crates/demo/src/fenced.rs
            ```
            """
        )
        headings, sections, _ = brief.parse(text)
        current = brief.select_current(sections)
        self.assertEqual(
            atlas_brief.atlas_names(text, headings, current),
            [
                "KeepMe",
                "method",
                "Short",
                "Item",
                "StructName",
                "EnumName",
                "function_name",
                "TraitName",
                "AliasName",
                "CONST_NAME",
                "module_name",
                "crates/demo/src/lib.rs",
                "crates/demo/src/other.rs",
                "tools-baseline.txt",
                "crates/demo/src/fenced.rs",
            ],
        )

    def test_at_most_sixteen_names(self) -> None:
        names = " ".join(f"`Name{index:02d}`" for index in range(20))
        text = f"# T911 — cap\n\n## Task\n\n## Interface\n\n{names}\n"
        headings, sections, _ = brief.parse(text)
        current = brief.select_current(sections)
        found = atlas_brief.atlas_names(text, headings, current)
        self.assertEqual(len(found), 16)
        self.assertEqual(found[0], "Name00")
        self.assertEqual(found[-1], "Name15")

    def test_attempt2_reads_every_interface_and_owns_heading_in_file_order(self) -> None:
        # Attempt 2 item 1: per-part `### Interface`/`### Owns` headings live
        # under history sections, so `build_interface` alone sees none of them.
        text = textwrap.dedent(
            """\
            # T912 — per-part headings

            ## Task

            base

            ## Shared interface

            `SharedType`

            ## Part A

            ### Interface

            `AlphaType` `shared_name`

            ### Owns

            `crates/demo/src/a.rs`

            ## Part B

            ### Interface

            `BetaType`

            #### Owns

            `crates/demo/src/b.rs`
            """
        )
        headings, sections, _ = brief.parse(text)
        current = brief.select_current(sections)
        self.assertEqual(
            atlas_brief.atlas_names(text, headings, current),
            [
                "SharedType",
                "AlphaType",
                "shared_name",
                "crates/demo/src/a.rs",
                "BetaType",
                "crates/demo/src/b.rs",
            ],
        )


class AtlasSection(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = AtlasRepo()
        self.addCleanup(self.repo.close)

    def names(self, *names: str) -> list[str]:
        return atlas_brief.atlas_section(list(names), str(self.repo.graph_path), str(self.repo.root))

    def test_a1_only_exact_matches_count(self) -> None:
        lines = self.names("DemoThing")
        matched = [line for line in lines if line.startswith("`DemoThing`")]
        self.assertEqual(len(matched), 2)
        self.assertTrue(all("(symbol)" in line for line in matched))
        self.assertFalse(any("DemoThingExtra" in line for line in lines))
        self.assertNotIn("(task)", "\n".join(lines))
        self.assertEqual(
            self.names("Demo"),
            ["Not in the index (new, private, or added since it was built): Demo"],
        )
        self.assertEqual(
            self.names("t_one"),
            ["Not in the index (new, private, or added since it was built): t_one"],
        )
        self.assertEqual(
            self.names("docs/guide.md"),
            ["Not in the index (new, private, or added since it was built): docs/guide.md"],
        )
        self.assertEqual(
            self.names("crates/demo/src/other.rs"),
            ["`crates/demo/src/other.rs` (file) crates/demo/src/other.rs"],
        )

    def test_a2_line_format_caps_sorting_and_empty_parts(self) -> None:
        lines = self.names("DemoThing", "crpg-demo", "Popular", "Plain", "Many")
        self.assertEqual(
            lines,
            [
                "`DemoThing` (symbol) crates/demo/src/lib.rs:10 · used by: alpha, beta · "
                "tests: demo_tests::t_one, demo_tests::t_two",
                "`DemoThing` (symbol) crates/demo/src/other.rs:7",
                "`crpg-demo` (crate) crates/demo/Cargo.toml · used by: crpg-other",
                "`Popular` (symbol) crates/demo/src/lib.rs:50 · "
                "used by: use_a, use_b, use_c, use_d (+2) · "
                "tests: demo_tests::test_a, demo_tests::test_b, demo_tests::test_c (+2)",
                "`Plain` (symbol) crates/demo/src/lib.rs:40",
                "`Many` (symbol) crates/demo/src/lib.rs:60",
                "`Many` (symbol) crates/demo/src/lib.rs:61",
                "`Many` (symbol) crates/demo/src/lib.rs:62",
            ],
        )
        self.assertEqual(
            self.names("DemoThing", "Plain"), lines[:2] + lines[4:5]
        )
        self.assertEqual(
            self.names("DemoThing", "crpg-demo", "Popular", "Plain", "Many"), lines
        )

    def test_a3_unmatched_names_share_one_last_line(self) -> None:
        lines = self.names("DemoThing", "ZetaMissing", "AlphaMissing")
        self.assertEqual(len(lines), 3)
        self.assertEqual(
            lines[-1],
            "Not in the index (new, private, or added since it was built): "
            "AlphaMissing, ZetaMissing",
        )
        self.assertNotIn("does not exist", "\n".join(lines))
        self.assertEqual(
            sum(1 for line in lines if line.startswith("Not in the index")), 1
        )

    def test_a4_stale_first_line_and_starred_changed_paths(self) -> None:
        repo = AtlasRepo(stale=True)
        self.addCleanup(repo.close)
        lines = atlas_brief.atlas_section(
            ["DemoThing", "OtherThing"], str(repo.graph_path), str(repo.root)
        )
        self.assertEqual(
            lines[0],
            "Index is 2 commits behind; lines marked * point at files changed since: "
            "check those by hand.",
        )
        self.assertIn(
            "* `DemoThing` (symbol) crates/demo/src/lib.rs:10 · used by: alpha, beta · "
            "tests: demo_tests::t_one, demo_tests::t_two",
            lines,
        )
        self.assertIn("`DemoThing` (symbol) crates/demo/src/other.rs:7", lines)
        self.assertIn("`OtherThing` (symbol) crates/demo/src/other.rs:30", lines)
        self.assertFalse(any(line.startswith("* `OtherThing`") for line in lines))

    def test_a5_over_forty_lines_truncates_with_count(self) -> None:
        extras = []
        for index in range(41):
            extras.append(
                {
                    "id": f"symbol:crates/demo/src/lib.rs#extra::ExtraName{index:02d}",
                    "kind": "symbol",
                    "name": f"ExtraName{index:02d}",
                    "path": "crates/demo/src/lib.rs",
                    "span": {
                        "path": "crates/demo/src/lib.rs",
                        "start_line": 100 + index,
                    },
                }
            )
        self.repo.write_graph(self.repo.head, extra_nodes=extras)
        names = [f"ExtraName{index:02d}" for index in range(41)]
        lines = self.names(*names)
        self.assertEqual(len(lines), 40)
        self.assertEqual(lines[0], "`ExtraName00` (symbol) crates/demo/src/lib.rs:100")
        self.assertEqual(lines[-2], "`ExtraName38` (symbol) crates/demo/src/lib.rs:138")
        self.assertEqual(lines[-1], "… 2 more names not shown")
        forty = self.names(*names[:40])
        self.assertEqual(len(forty), 40)
        self.assertEqual(forty[-1], "`ExtraName39` (symbol) crates/demo/src/lib.rs:139")

    def test_a6_missing_unreadable_refused_and_no_names_one_line_exit_zero(self) -> None:
        missing = atlas_brief.atlas_section(
            ["DemoThing"], str(self.repo.root / "no-graph.json"), str(self.repo.root)
        )
        self.assertEqual(len(missing), 1)
        self.assertIn("No Atlas graph", missing[0])

        unreadable_path = self.repo.root / "broken.json"
        unreadable_path.write_text("{not json", encoding="utf-8")
        unreadable = atlas_brief.atlas_section(
            ["DemoThing"], str(unreadable_path), str(self.repo.root)
        )
        self.assertEqual(len(unreadable), 1)
        self.assertIn("unreadable", unreadable[0])

        refused_path = self.repo.root / "refused.json"
        refused_path.write_text(
            json.dumps({"schema_version": "other/1", "nodes": [], "edges": []}),
            encoding="utf-8",
        )
        refused = atlas_brief.atlas_section(
            ["DemoThing"], str(refused_path), str(self.repo.root)
        )
        self.assertEqual(len(refused), 1)
        self.assertIn("schema refused", refused[0])

        no_names = atlas_brief.atlas_section(
            [], str(self.repo.graph_path), str(self.repo.root)
        )
        self.assertEqual(len(no_names), 1)
        self.assertIn("No names", no_names[0])
        for line in missing + unreadable + refused + no_names:
            self.assertNotIn("\n", line)

    def test_attempt2_plain_backtick_words_are_skipped(self) -> None:
        # Attempt 2 item 2: a bare lowercase backticked word is a command word,
        # not a type; it is neither asked about nor listed as unmatched.
        world = {
            "id": "module:crates/demo/src/world.rs#world",
            "kind": "module",
            "name": "world",
            "qualified_name": "world",
            "path": "crates/demo/src/world.rs",
            "span": {"path": "crates/demo/src/world.rs", "start_line": 1, "end_line": 1},
        }
        self.repo.write_graph(self.repo.head, extra_nodes=[world])
        text = textwrap.dedent(
            """\
            # T913 — plain words

            ## Task

            base

            ## Interface

            `DemoThing` `world` `area` `ability` `ruleset` `actions` `parse`
            `Type::method` `entry_area` `AreaType` `module::plain` `Vec`.

            ```rust
            pub struct plainthing {}
            pub mod othercase;
            ```
            """
        )
        headings, sections, _ = brief.parse(text)
        current = brief.select_current(sections)
        self.assertEqual(
            atlas_brief.atlas_names(text, headings, current),
            [
                "DemoThing",
                "method",
                "entry_area",
                "AreaType",
                "plain",
                "plainthing",
                "othercase",
            ],
        )


class OwnedFileFacts(unittest.TestCase):
    """T229b: file_facts and owned-path entries in the Atlas section."""

    OWNED_FILE = "\n".join(
        [
            "// leading comment",
            "pub struct Alpha<T> { value: T }",
            "pub(crate) enum Beta { A, B }",
            "pub(super) fn gamma() -> u8 { 0 }",
            'pub async unsafe extern "C" fn delta() {}',
            "pub const fn epsilon() -> u8 { 0 }",
            "const LIMIT: usize = 3;",
            "static mut COUNTER: u8 = 0;",
            "type Alias = u8;",
            "trait Shape {}",
            "mod helper;",
            "macro_rules! mac { () => {} }",
            "impl<T> Shape for Alpha<T> {}",
            "impl<T> Alpha<T> { }",
            "    fn indented() {}",
            "#[cfg(test)]",
            "mod tests {",
            "    fn inner() {}",
            "}",
            "pub fn after_tests() {}",
        ]
    ) + "\n"

    @staticmethod
    def owned_names(*paths: str, interface: str = "") -> list[str]:
        lines = ["# T950 — owned facts", "", "## Task", "", "base", ""]
        if interface:
            lines += ["## Interface", "", interface, ""]
        lines += ["### Files you own", ""]
        lines += [f"- `{path}`" for path in paths]
        text = "\n".join(lines) + "\n"
        headings, sections, _ = brief.parse(text)
        current = brief.select_current(sections)
        return atlas_brief.atlas_names(text, headings, current)

    def setUp(self) -> None:
        self.repo = AtlasRepo()
        self.addCleanup(self.repo.close)
        self.atlas = atlas_brief._import_atlas(str(self.repo.root))

    def facts(self, path: str, nodes: list[dict] | None = None, edges: list[dict] | None = None) -> list[str]:
        if nodes is not None or edges is not None:
            self.repo.write_graph(self.repo.head, extra_nodes=nodes, extra_edges=edges)
        graph = self.atlas.load_graph(str(self.repo.graph_path))
        index = self.atlas.Index(graph)
        return atlas_brief.file_facts(self.atlas, index, path, str(self.repo.root))

    def write_extra(self, path: str, content: str) -> None:
        target = self.repo.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="")

    @staticmethod
    def node(node_id: str, kind: str, name: str, path: str, line: int | None = None) -> dict:
        node = {"id": node_id, "kind": kind, "name": name, "path": path}
        if line is not None:
            node["span"] = {"path": path, "start_line": line, "end_line": line}
        return node

    @staticmethod
    def edge(kind: str, source: str, target: str) -> dict:
        return {
            "id": f"{kind}:{source}>{target}",
            "kind": kind,
            "from": source,
            "to": target,
        }

    def test_b1_outline_and_cap(self) -> None:
        path = "crates/demo/src/owned.rs"
        self.write_extra(path, self.OWNED_FILE)
        facts = self.facts(path)
        self.assertEqual(
            facts[0],
            "`crates/demo/src/owned.rs` · 20 lines · items: Alpha:2, Beta:3, gamma:4, "
            "delta:5, epsilon:6, LIMIT:7, COUNTER:8, Alias:9, Shape:10, helper:11, "
            "mac:12, impl Shape for Alpha:13, impl Alpha:14, tests mod:17",
        )
        many = "crates/demo/src/many.rs"
        self.write_extra(many, "".join(f"pub fn f{index}() {{}}\n" for index in range(43)))
        self.assertEqual(
            self.facts(many)[0],
            "`crates/demo/src/many.rs` · 43 lines · items: "
            + ", ".join(f"f{index}:{index + 1}" for index in range(40))
            + " (+3)",
        )

    def test_b2_uses_line(self) -> None:
        path = "crates/demo/src/facts.rs"
        self.write_extra(path, "pub fn anchor() {}\n")
        own_module = self.node("module:facts#facts", "module", "facts", path, 1)
        anchor = self.node("symbol:facts#Anchor", "symbol", "Anchor", path, 1)
        nodes = [own_module, anchor]
        edges = [self.edge("imports", own_module["id"], anchor["id"])]
        for index in range(14):
            target_path = f"crates/demo/src/dep_{index:02d}.rs"
            target = self.node(
                f"symbol:dep{index}#Target{index:02d}",
                "symbol",
                f"Target{index:02d}",
                target_path,
                10 + index,
            )
            nodes.append(target)
            edges.append(self.edge("imports", own_module["id"], target["id"]))
        facts = self.facts(path, nodes, edges)
        expected = ", ".join(
            f"Target{index:02d} crates/demo/src/dep_{index:02d}.rs:{10 + index}"
            for index in range(12)
        )
        self.assertIn(f"  uses: {expected} (+2)", facts)
        self.assertFalse(any("Anchor" in line for line in facts))

    def test_b3_used_by_line(self) -> None:
        path = "crates/demo/src/facts.rs"
        self.write_extra(path, "pub fn anchor() {}\n")
        own_module = self.node("module:facts#facts", "module", "facts", path, 1)
        anchor = self.node("symbol:facts#Anchor", "symbol", "Anchor", path, 1)
        same_module = self.node("module:facts#same", "module", "same", path, 1)
        nodes = [own_module, anchor, same_module]
        edges = [
            self.edge("imports", same_module["id"], anchor["id"]),
        ]
        for index in range(14):
            source_path = f"crates/demo/src/src_{index:02d}.rs"
            source = self.node(
                f"module:src{index}#Source{index:02d}",
                "module",
                f"Source{index:02d}",
                source_path,
                1,
            )
            nodes.append(source)
            edges.append(self.edge("imports", source["id"], own_module["id"]))
            if index == 0:
                edges.append(self.edge("imports", source["id"], anchor["id"]))
        facts = self.facts(path, nodes, edges)
        expected = ", ".join(f"Source{index:02d}" for index in range(12))
        self.assertIn(f"  used by: {expected} (+2)", facts)
        self.assertNotIn("same", " ".join(facts))

    def test_b4_tests_line_and_tests_mod_fallback(self) -> None:
        path = "crates/demo/src/facts.rs"
        self.write_extra(path, "pub fn anchor() {}\n")
        own_module = self.node("module:facts#facts", "module", "facts", path, 1)
        anchor = self.node("symbol:facts#Anchor", "symbol", "Anchor", path, 1)
        beta = self.node("symbol:facts#Beta", "symbol", "Beta", path, 2)
        nodes = [own_module, anchor, beta]
        edges: list[dict] = []

        def add_tests(target_id: str, test_path: str, names: list[str]) -> None:
            for name in names:
                test_id = f"test:{test_path}#{name}"
                nodes.append(
                    self.node(test_id, "test", name, test_path)
                )
                edges.append(self.edge("tested_by", target_id, test_id))

        add_tests(anchor["id"], "crates/demo/tests/gamma_tests.rs", ["g1", "g2", "g3"])
        add_tests(beta["id"], "crates/demo/tests/gamma_tests.rs", ["g1"])
        add_tests(anchor["id"], "crates/demo/tests/alpha_tests.rs", ["a1", "a2"])
        add_tests(beta["id"], "crates/demo/tests/alpha_tests.rs", ["a1"])
        add_tests(own_module["id"], "crates/demo/tests/beta_tests.rs", ["b1"])
        for stem in ("delta", "epsilon", "eta", "zeta"):
            add_tests(
                beta["id"],
                f"crates/demo/tests/{stem}_tests.rs",
                [f"{stem}_1"],
            )
        facts = self.facts(path, nodes, edges)
        self.assertIn(
            "  tests: crates/demo/tests/gamma_tests.rs (3), "
            "crates/demo/tests/alpha_tests.rs (2), "
            "crates/demo/tests/beta_tests.rs (1), "
            "crates/demo/tests/delta_tests.rs (1), "
            "crates/demo/tests/epsilon_tests.rs (1), "
            "crates/demo/tests/eta_tests.rs (1) (+1)",
            facts,
        )
        fallback = "crates/demo/src/fallback.rs"
        self.write_extra(fallback, "pub fn only() {}\n#[cfg(test)]\nmod tests {\n}\n")
        fallback_facts = self.facts(fallback, [], [])
        self.assertIn("  tests: none in the index (it cannot see tests that run a binary); the module's own tests mod:3", fallback_facts)

    def test_b5_empty_lines_omitted_and_graph_lacking_file(self) -> None:
        path = "crates/demo/src/hidden.rs"
        self.write_extra(path, "pub fn hidden() {}\n")
        names = self.owned_names(path, interface="`NoSuchName`")
        lines = atlas_brief.atlas_section(names, str(self.repo.graph_path), str(self.repo.root))
        self.assertIn("`crates/demo/src/hidden.rs` · 1 lines · items: hidden:1", lines)
        self.assertNotIn("crates/demo/src/hidden.rs", "\n".join(
            line for line in lines if line.startswith("Not in the index")
        ))
        self.assertIn(
            "Not in the index (new, private, or added since it was built): NoSuchName",
            lines,
        )
        self.assertEqual(len(lines), 2)
        # A graph file with only a uses line omits the empty used by and tests lines.
        uses_path = "crates/demo/src/uses_only.rs"
        self.write_extra(uses_path, "pub fn u() {}\n")
        module = self.node("module:uses#uses", "module", "uses", uses_path, 1)
        target = self.node("symbol:target#T", "symbol", "T", "crates/demo/src/t.rs", 4)
        graph_facts = self.facts(
            uses_path, [module, target], [self.edge("imports", module["id"], target["id"])]
        )
        self.assertEqual(
            graph_facts,
            [
                "`crates/demo/src/uses_only.rs` · 1 lines · items: u:1",
                "  uses: T crates/demo/src/t.rs:4",
            ],
        )

    def test_b6_other_paths_and_new_files_line(self) -> None:
        self.write_extra("docs/owned.md", "# doc\n")
        self.write_extra("schemas/thing.json", "{}\n")
        new_a = "crates/demo/src/new_a.rs"
        new_b = "crates/demo/src/new_b.rs"
        names = self.owned_names(
            "docs/owned.md",
            "schemas/thing.json",
            new_b,
            new_a,
            interface="`NoSuchSymbol`",
        )
        lines = atlas_brief.atlas_section(names, str(self.repo.graph_path), str(self.repo.root))
        text = "\n".join(lines)
        self.assertNotIn("docs/owned.md", text)
        self.assertNotIn("schemas/thing.json", text)
        new_line = "New files (do not exist yet): " + ", ".join(sorted([new_a, new_b]))
        self.assertIn(new_line, lines)
        not_index = next(line for line in lines if line.startswith("Not in the index"))
        self.assertIn("NoSuchSymbol", not_index)
        self.assertLess(lines.index(new_line), lines.index(not_index))
        self.assertNotIn(new_a, not_index)
        self.assertNotIn(new_b, not_index)

    def test_b7_stale_mark_and_whole_block_cap(self) -> None:
        stale = AtlasRepo(stale=True)
        self.addCleanup(stale.close)
        names = self.owned_names("crates/demo/src/lib.rs")
        lines = atlas_brief.atlas_section(names, str(stale.graph_path), str(stale.root))
        self.assertTrue(lines[0].startswith("Index is 2 commits behind;"))
        self.assertTrue(lines[1].startswith("`crates/demo/src/lib.rs` · 2 lines · items: DemoThing:1"))
        self.assertFalse(lines[1].startswith("* "))
        self.assertEqual(
            lines[2],
            "*   used by: alpha, beta, use_a, use_b, use_c, use_d, use_e, use_f",
        )
        self.assertEqual(lines[3], "  tests: crates/demo/tests/demo_tests.rs (7)")
        # A changed file with only line 1 gets no star.
        only = stale.root / "crates" / "demo" / "src" / "only.rs"
        only.write_text("pub fn only() {}\n", encoding="utf-8")
        stale._git("add", "crates/demo/src/only.rs")
        stale._git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-q", "-m", "only")
        only_names = self.owned_names("crates/demo/src/only.rs")
        only_lines = atlas_brief.atlas_section(only_names, str(stale.graph_path), str(stale.root))
        only_outline = [line for line in only_lines if line.startswith("`crates/demo/src/only.rs`")]
        self.assertEqual(len(only_outline), 1)
        self.assertFalse(only_outline[0].startswith("* "))
        self.assertFalse(any("only.rs" in line and line.startswith("* ") for line in only_lines))

        # The cap keeps or drops a file block whole.
        extras = []
        for index in range(39):
            extras.append(
                {
                    "id": f"symbol:crates/demo/src/lib.rs#extra::ExtraName{index:02d}",
                    "kind": "symbol",
                    "name": f"ExtraName{index:02d}",
                    "path": "crates/demo/src/lib.rs",
                    "span": {
                        "path": "crates/demo/src/lib.rs",
                        "start_line": 100 + index,
                    },
                }
            )
        self.repo.write_graph(self.repo.head, extra_nodes=extras)
        capped = "crates/demo/src/capped.rs"
        self.write_extra(capped, "pub fn capped() {}\n#[cfg(test)]\nmod tests {\n}\n")
        all_names = atlas_brief._AtlasNames(
            [f"ExtraName{index:02d}" for index in range(39)] + [capped], [capped]
        )
        capped_lines = atlas_brief.atlas_section(all_names, str(self.repo.graph_path), str(self.repo.root))
        self.assertEqual(len(capped_lines), 40)
        self.assertEqual(capped_lines[-1], "… 1 more names not shown")
        self.assertNotIn(f"`{capped}`", "\n".join(capped_lines))
        self.assertNotIn("only the module's own tests", "\n".join(capped_lines))
        few_names = atlas_brief._AtlasNames(
            [f"ExtraName{index:02d}" for index in range(35)] + [capped], [capped]
        )
        kept_lines = atlas_brief.atlas_section(few_names, str(self.repo.graph_path), str(self.repo.root))
        self.assertEqual(len(kept_lines), 37)
        self.assertIn(f"`{capped}` · 4 lines · items: capped:1, tests mod:3", kept_lines)
        self.assertIn("  tests: none in the index (it cannot see tests that run a binary); the module's own tests mod:3", kept_lines)

    def test_b8_brace_groups_expand_and_globs_skip(self) -> None:
        body = (
            "- `crates/demo/src/{alpha,beta}.rs`\n"
            "- `crates/demo/src/*.rs`\n"
            "- `crates/demo/src/gamma.rs`\n"
        )
        self.assertEqual(
            atlas_brief._owns_paths(body),
            [
                "crates/demo/src/alpha.rs",
                "crates/demo/src/beta.rs",
                "crates/demo/src/gamma.rs",
            ],
        )
        names = self.owned_names(
            "crates/demo/src/{one,two}.rs",
            "crates/demo/src/*.rs",
            "crates/demo/src/three.rs",
        )
        self.assertEqual(
            names,
            [
                "crates/demo/src/one.rs",
                "crates/demo/src/two.rs",
                "crates/demo/src/three.rs",
            ],
        )


if __name__ == "__main__":
    unittest.main()
