#!/usr/bin/env python3
"""Rust-only gate: every new or changed Rust test must contain an assertion.

A standalone command for an ``[[gate]]`` of a Rust project, e.g.

    [[gate]]
    name = "asserts"
    run = "{python} {scripts}/extras/rust_asserts.py {files}"
    when = ["**/*.rs"]

Usage:
    rust_asserts.py [--base REF] [--limit N] FILE [FILE...]

A test counts as new or changed when it is absent from FILE at REF, or its
body differs. REF defaults to ``$AW_BASE`` (verify_task.py sets it for gates);
with neither, every test counts as new. Files are read from the current
folder, the base text with ``git show REF:FILE`` there. A test is a function
with a ``#[test]``-style attribute inside ``#[cfg(test)]`` (anywhere in a
``tests/`` folder or a ``tests.rs``), or any function inside ``proptest!``.
Exit 0: all assert; 1: some do not (one ``path:line name`` line each, at most
--limit, default 20, then ``... and N more``); 2: usage.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

# `asserts`: a new or changed Rust test must contain an assertion.
_TEST_ATTR = re.compile(r"#\s*\[\s*(?:\w+\s*::\s*)*test\b")
_SHOULD_PANIC = re.compile(r"#\s*\[\s*should_panic\b")
_CFG_TEST_MOD = re.compile(r"#\s*\[\s*cfg\s*\(\s*test\s*\)\s*\]\s*mod\s+([A-Za-z_]\w*)")
_ASSERT_MACRO = re.compile(r"\b(?:debug_assert\w*|assert\w*)\s*!")
_PROP_ASSERT = re.compile(r"\bprop_assert\w*\s*!")
_PANIC = re.compile(r"\bpanic\s*!")
_UNREACHABLE = re.compile(r"\bunreachable\s*!")
_UNWRAP_ERR = re.compile(r"\.\s*unwrap_err\s*\(")
_EXPECT_ERR = re.compile(r"\.\s*expect_err\s*\(")
# `.unwrap()` panics on Err/None, so it asserts like `.expect()` does: the
# bare `expect` prefix below already matches `.expect(`, and this marker
# covers `.unwrap()`.
_UNWRAP = re.compile(r"\.\s*unwrap\s*\(")
# Turbofish with one level of nested angles (`::<T>`, `::<Vec<u8>>`).
_TURBOFISH = r"(?:\s*::\s*<(?:[^;{}<>]|<[^;{}<>]*>)*>)?"
# Assertion-helper prefixes, with or without the `_` (`check(` counts) and
# with optional turbofish (`assert_send_sync::<T>()` counts).
_HELPER_CALL = re.compile(
    r"\b(?:assert|check|expect|validate)(?:_\w*)?" + _TURBOFISH + r"\s*\("
)
# A call to any function, with optional turbofish; the callee resolves
# against functions defined in the same file (method calls do not).
_CALL_RE = re.compile(r"\b([A-Za-z_]\w*)" + _TURBOFISH + r"\s*\(")
_MACRO_RULES_RE = re.compile(r"\bmacro_rules\s*!\s*([A-Za-z_]\w*)")

def _mask_rust(text: str) -> str:
    """Mask comments and string/char literals with spaces, keeping newlines.

    The mask is the same length as the input, so offsets and line numbers
    still line up; braces inside comments or literals become spaces, which
    keeps the small brace matcher honest.
    """
    out = list(text)
    n = len(text)
    i = 0
    while i < n:
        two = text[i : i + 2]
        if two == "//":
            end = text.find("\n", i)
            if end == -1:
                end = n
            for k in range(i, end):
                out[k] = " "
            i = end
        elif two == "/*":
            depth = 1
            out[i] = " "
            out[i + 1] = " "
            i += 2
            while i < n and depth > 0:
                if text[i : i + 2] == "/*":
                    out[i] = " "
                    out[i + 1] = " "
                    depth += 1
                    i += 2
                elif text[i : i + 2] == "*/":
                    out[i] = " "
                    out[i + 1] = " "
                    depth -= 1
                    i += 2
                else:
                    if text[i] != "\n":
                        out[i] = " "
                    i += 1
        elif re.match(r"b?r(#+)?\"", text[i:]):
            hashes = re.match(r"b?r(#+)?\"", text[i:]).group(1) or ""
            opener_len = len(re.match(r"b?r(#+)?\"", text[i:]).group(0))
            closer = '"' + hashes
            end = text.find(closer, i + opener_len)
            end = n if end == -1 else end + len(closer)
            for k in range(i, end):
                if text[k] != "\n":
                    out[k] = " "
            i = end
        elif text[i] == "b" and i + 1 < n and text[i + 1] in "\"'":
            quote = text[i + 1]
            if quote == '"':
                j = i + 2
                while j < n:
                    if text[j] == "\\":
                        j += 2
                        continue
                    if text[j] == '"':
                        j += 1
                        break
                    j += 1
                for k in range(i, min(j, n)):
                    if text[k] != "\n":
                        out[k] = " "
                i = j
            else:
                match = re.match(r"b'(?:\\.|[^'\\\n])'", text[i:])
                if match:
                    for k in range(i, i + len(match.group(0))):
                        out[k] = " "
                    i += len(match.group(0))
                else:
                    i += 1
        elif text[i] == '"':
            j = i + 1
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == '"':
                    j += 1
                    break
                if text[j] == "\n":
                    break
                j += 1
            for k in range(i, min(j, n)):
                if text[k] != "\n":
                    out[k] = " "
            i = j
        elif text[i] == "'":
            match = re.match(r"'(?:\\.|[^'\\\n])'", text[i:])
            if match:
                for k in range(i, i + len(match.group(0))):
                    out[k] = " "
                i += len(match.group(0))
            else:
                # A lifetime (`'a`), not a literal.
                i += 1
        else:
            i += 1
    return "".join(out)


def _match_brace(masked: str, opener: int) -> int | None:
    """The offset of the `}` closing the `{` at `opener` (masked text)."""
    depth = 0
    for i in range(opener, len(masked)):
        if masked[i] == "{":
            depth += 1
        elif masked[i] == "}":
            depth -= 1
            if depth == 0:
                return i
    return None


def _match_pair(masked: str, opener: int, open_ch: str, close_ch: str) -> int | None:
    depth = 0
    for i in range(opener, len(masked)):
        if masked[i] == open_ch:
            depth += 1
        elif masked[i] == close_ch:
            depth -= 1
            if depth == 0:
                return i
    return None


def _in_tests_dir(path: str) -> bool:
    """Whether `path` is an integration-test file: under a `tests/` folder or `tests.rs`."""
    if not path.endswith(".rs"):
        return False
    parts = path.replace("\\", "/").split("/")
    if os.path.basename(path) == "tests.rs":
        return True
    return "tests" in parts[:-1]


_FN_RE = re.compile(
    r"(?P<attrs>(?:#\s*\[[^\]]*\]\s*|#\s*test\b\s*)*)"
    r"(?P<decl>(?:pub\s*(?:\([^)]*\))?\s*)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?"
    r"fn\s+(?P<name>[A-Za-z_]\w*))"
)
_PROptest_RE = re.compile(r"\bproptest\s*!")


def _macro_rules_ranges(masked: str) -> list[tuple[int, int]]:
    """Ranges of `macro_rules!` bodies; tests generated inside are not checked.

    A `#[test] fn v1() { super::$name(super::V1); }` inside a `macro_rules!`
    body only delegates to the function it names, so the check exempts it
    and judges the delegate instead.
    """
    closers = {"{": "}", "(": ")", "[": "]"}
    ranges: list[tuple[int, int]] = []
    for found in _MACRO_RULES_RE.finditer(masked):
        j = found.end()
        while j < len(masked) and masked[j] in " \t\n\r":
            j += 1
        if j < len(masked) and masked[j] in closers:
            close = _match_pair(masked, j, masked[j], closers[masked[j]])
            if close is not None:
                ranges.append((j, close))
    return ranges


def _file_functions(masked: str) -> dict[str, list[str]]:
    """Every `fn name` in the file mapped to its masked bodies."""
    found: dict[str, list[str]] = {}
    for match in _FN_RE.finditer(masked):
        brace = masked.find("{", match.end())
        if brace == -1:
            continue
        if ";" in masked[match.end() : brace]:
            continue
        close = _match_brace(masked, brace)
        if close is None:
            continue
        found.setdefault(match.group("name"), []).append(masked[brace + 1 : close])
    return found


def _body_asserts(code: str) -> bool:
    """Whether masked code holds an assertion marker (A0-14 Behaviour 2)."""
    return bool(
        _ASSERT_MACRO.search(code)
        or _PROP_ASSERT.search(code)
        or _PANIC.search(code)
        or _UNREACHABLE.search(code)
        or _UNWRAP_ERR.search(code)
        or _EXPECT_ERR.search(code)
        or _UNWRAP.search(code)
        or _HELPER_CALL.search(code)
    )


def _helper_passes(
    name: str, helpers: dict[str, list[str]], seen: frozenset[str], depth: int
) -> bool:
    """Whether the same-file function `name` asserts, transitively to depth 3."""
    if depth <= 0 or name in seen:
        return False
    bodies = helpers.get(name)
    if not bodies:
        return False
    seen = seen | {name}
    for body in bodies:
        if body.strip() == "":
            continue
        if _body_asserts(body):
            return True
    for body in bodies:
        if body.strip() == "":
            continue
        for call in _CALL_RE.finditer(body):
            if call.start() > 0 and body[call.start() - 1] == ".":
                continue
            if _helper_passes(call.group(1), helpers, seen, depth - 1):
                return True
    return False


def _calls_asserting_helper(code: str, helpers: dict[str, list[str]]) -> bool:
    """Whether masked code calls a same-file function whose body asserts."""
    for call in _CALL_RE.finditer(code):
        if call.start() > 0 and code[call.start() - 1] == ".":
            continue
        if _helper_passes(call.group(1), helpers, frozenset(), 3):
            return True
    return False


def _rust_tests(masked: str, original: str, tests_dir: bool) -> list[dict]:
    """Test functions in a file: name, line, bodies, `should_panic`.

    `masked` is `_mask_rust(original)`; offsets line up. In an integration
    tests dir every `#[test]`-style function counts; elsewhere only ones
    inside a `#[cfg(test)]` module do. Any function inside a `proptest!`
    block counts, including its `#test` functions. Functions inside a
    `macro_rules!` body never count: they only delegate to the function
    they name.
    """
    cfg_ranges: list[tuple[int, int]] = []
    for found in _CFG_TEST_MOD.finditer(masked):
        brace = masked.find("{", found.end())
        if brace == -1:
            continue
        if ";" in masked[found.end() : brace]:
            continue
        close = _match_brace(masked, brace)
        if close is not None:
            cfg_ranges.append((brace, close))
    proptest_ranges: list[tuple[int, int]] = []
    for found in _PROptest_RE.finditer(masked):
        j = found.end()
        while j < len(masked) and masked[j] in " \t\n\r":
            j += 1
        if j < len(masked) and masked[j] in "{(":
            close = _match_pair(
                masked, j, masked[j], "}" if masked[j] == "{" else ")"
            )
            if close is not None:
                proptest_ranges.append((j, close))

    tests: list[dict] = []
    macro_ranges = _macro_rules_ranges(masked)
    for found in _FN_RE.finditer(masked):
        attrs = found.group("attrs") or ""
        name = found.group("name")
        if any(s <= found.start() < e for s, e in macro_ranges):
            continue
        in_proptest = any(s <= found.start() < e for s, e in proptest_ranges)
        in_cfg = any(s <= found.start() < e for s, e in cfg_ranges)
        if in_proptest:
            is_test = True
        elif tests_dir:
            is_test = bool(_TEST_ATTR.search(attrs))
        else:
            is_test = bool(_TEST_ATTR.search(attrs)) and in_cfg
        if not is_test:
            continue
        brace = masked.find("{", found.end())
        if brace == -1:
            continue
        if ";" in masked[found.end() : brace]:
            continue
        close = _match_brace(masked, brace)
        if close is None:
            continue
        line = original.count("\n", 0, found.start("name")) + 1
        tests.append(
            {
                "name": name,
                "line": line,
                "body_masked": masked[brace + 1 : close],
                "body_raw": original[brace + 1 : close],
                "should_panic": bool(_SHOULD_PANIC.search(attrs)),
                "in_proptest": in_proptest,
            }
        )
    return tests


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return None


def _base_text(base: str | None, path: str) -> str | None:
    if not base:
        return None
    result = subprocess.run(
        ["git", "show", f"{base}:{path}"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return result.stdout if result.returncode == 0 else None


def failures_in(path: str, new: str, base: str | None) -> list[tuple[str, int, str]]:
    """The new or changed tests of one file that assert nothing."""
    tests_dir = _in_tests_dir(path)
    new_tests = _rust_tests(_mask_rust(new), new, tests_dir)
    if not new_tests:
        return []
    helpers = _file_functions(_mask_rust(new))
    if base is None:
        changed = new_tests
    else:
        by_name: dict[str, list[tuple[str, bool]]] = {}
        for item in _rust_tests(_mask_rust(base), base, tests_dir):
            by_name.setdefault(item["name"], []).append((item["body_raw"], item["should_panic"]))
        changed = [
            item
            for item in new_tests
            if not any(
                body == item["body_raw"] and panic == item["should_panic"]
                for body, panic in by_name.get(item["name"], [])
            )
        ]
    found: list[tuple[str, int, str]] = []
    for item in changed:
        # An empty (or comment-only) body fails whatever else surrounds it.
        if item["body_masked"].strip() == "":
            found.append((path, item["line"], item["name"]))
        elif item["should_panic"]:
            continue
        elif _body_asserts(item["body_masked"]):
            continue
        elif item["in_proptest"]:
            # A proptest! property holds without an explicit assertion: the
            # property itself is "does not panic". Only empty bodies fail.
            continue
        elif _calls_asserting_helper(item["body_masked"], helpers):
            continue
        else:
            found.append((path, item["line"], item["name"]))
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="New or changed Rust tests must assert.")
    parser.add_argument("files", nargs="+")
    parser.add_argument("--base", default=os.environ.get("AW_BASE") or None)
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args(argv)
    failures: list[tuple[str, int, str]] = []
    for path in args.files:
        if not path.endswith(".rs"):
            continue
        new = _read(path)
        if new is None:
            continue
        failures.extend(failures_in(path.replace("\\", "/"), new, _base_text(args.base, path)))
    if not failures:
        return 0
    failures.sort()
    print(f"{len(failures)} test(s) without assertion")
    for path, line, name in failures[: args.limit]:
        print(f"{path}:{line} {name}")
    if len(failures) > args.limit:
        print(f"... and {len(failures) - args.limit} more")
    return 1


if __name__ == "__main__":
    sys.exit(main())
