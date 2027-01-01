#!/usr/bin/env python3
"""The one place that knows a project's facts: ``agent-workflow.toml``.

Every script in this folder takes its project facts (root, slot folder, state
and backlog paths, protected files, ...) from here and from nowhere else. The
file is read with ``tomllib`` and checked strictly: an unknown key, a value of
the wrong type, a bad regular expression or a missing required key is a
``ConfigError`` whose message names the file and the key. Standard library only.

    cfg = load()                      # explicit root, $AW_REPO, or nearest parent
    cfg.name, cfg.slots.dir, cfg.paths.state, cfg.protected.files, ...

The format is documented in CONFIGURATION.md ("The settings file").
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_NAME = "agent-workflow.toml"
ENV_REPO = "AW_REPO"


class ConfigError(Exception):
    """The settings file is missing or wrong; the message says where."""


# -- finding the project ---------------------------------------------------


def discover(start: str | os.PathLike[str] | None = None) -> Path | None:
    """The nearest folder at or above *start* (default: cwd) holding the file."""
    cur = Path(start if start is not None else os.getcwd()).resolve()
    if cur.is_file():
        cur = cur.parent
    for candidate in (cur, *cur.parents):
        if (candidate / CONFIG_NAME).is_file():
            return candidate
    return None


def resolve_root(
    explicit: str | os.PathLike[str] | None = None,
    start: str | os.PathLike[str] | None = None,
) -> Path:
    """The project root: *explicit*, then ``$AW_REPO``, then the nearest parent
    of *start* (default: the current directory) that holds the settings file.

    Raises ``ConfigError`` when there is none; an explicit root or ``$AW_REPO``
    that lacks the file is an error too, never a silent fall-through.
    """
    chosen = explicit if explicit not in (None, "") else os.environ.get(ENV_REPO) or None
    if chosen is not None:
        path = Path(chosen).resolve()
        if path.is_file() and path.name == CONFIG_NAME:
            path = path.parent
        if not (path / CONFIG_NAME).is_file():
            raise ConfigError(f"{path / CONFIG_NAME}: file not found")
        return path
    found = discover(start)
    if found is None:
        where = Path(start if start is not None else os.getcwd()).resolve()
        raise ConfigError(
            f"{CONFIG_NAME}: not found in {where} or any parent folder; "
            f"this project has no agent workflow settings (set ${ENV_REPO} or "
            f"create the file at the project root)"
        )
    return found


# -- typed result ----------------------------------------------------------


@dataclass(frozen=True)
class Slots:
    dir: Path
    build: tuple[int, ...] = (1,)
    docs: tuple[int, ...] = ()
    max_builds: int = 1
    generated: tuple[str, ...] = ()  # untracked output folders; they never occupy a slot


@dataclass(frozen=True)
class Paths:
    """Paths relative to the project root, with ``/`` separators."""

    state: str = "docs/PROJECT_STATE.md"
    backlog: str = "tasks/BACKLOG.md"
    tasks: str = "tasks"
    lessons: str = "docs/LESSONS.md"
    runs: str = ".agents"
    adr: str = "docs/adr"


@dataclass(frozen=True)
class Protected:
    files: tuple[str, ...] = ()
    dirs: tuple[str, ...] = ()
    goldens: tuple[str, ...] = ()


@dataclass(frozen=True)
class Tests:
    files: tuple[str, ...] = ()
    case: re.Pattern[str] | None = None
    assert_: re.Pattern[str] | None = None
    skip: re.Pattern[str] | None = None


@dataclass(frozen=True)
class Gate:
    name: str
    run: str
    when: tuple[str, ...] | None = None  # None = always
    timeout: int = 300
    docs: bool = False


@dataclass(frozen=True)
class Forbid:
    """A pattern that must not appear on an ADDED line of a matching file."""

    name: str
    pattern: re.Pattern[str]
    files: tuple[str, ...]
    except_: tuple[str, ...] = ()


@dataclass(frozen=True)
class Checks:
    docsig: bool = False  # true: new docs need a signed agent-log entry (verify_task.py)
    min_free_gb: int = 3  # verify_task.py refuses to run gates below this; 0 = no check


@dataclass(frozen=True)
class Format:
    files: tuple[str, ...]
    run: str


@dataclass(frozen=True)
class BriefSection:
    """A section brief.py adds after the Interface: the output of a command."""

    heading: str
    run: str
    timeout: int = 60


@dataclass(frozen=True)
class Config:
    root: Path
    file: Path
    name: str
    main_branch: str
    slots: Slots
    paths: Paths
    units: str | None = None  # e.g. "crates/{unit}"
    protected: Protected = field(default_factory=Protected)
    tests: Tests = field(default_factory=Tests)
    gates: tuple[Gate, ...] = ()
    formats: tuple[Format, ...] = ()
    forbids: tuple[Forbid, ...] = ()
    checks: Checks = field(default_factory=Checks)
    brief_sections: tuple[BriefSection, ...] = ()

    def path(self, rel: str) -> Path:
        """An absolute path for one of the root-relative strings."""
        return self.root / rel

    def agent(self, role: str) -> str:
        """The OpenCode agent name of *role*: ``<name>-<role>``."""
        return f"{self.name}-{role}"


# -- checking --------------------------------------------------------------

_KINDS = {
    "str": "a string",
    "int": "an integer",
    "bool": "true or false",
    "strlist": "a list of strings",
    "intlist": "a list of integers",
    "regex": "a regular expression (a string)",
}
_REQUIRED = object()


class _Reader:
    def __init__(self, file: Path) -> None:
        self.file = file

    def err(self, where: str, message: str) -> ConfigError:
        return ConfigError(f"{self.file}: {where}: {message}")

    def table(self, value: object, where: str) -> dict:
        if not isinstance(value, dict):
            raise self.err(where, "must be a table")
        return value

    def check(self, table: dict, where: str, spec: dict[str, tuple[str, object]]) -> dict:
        """Check *table* against *spec* (key -> (kind, default or _REQUIRED))."""
        prefix = where
        for key in table:
            if key not in spec:
                raise self.err(
                    f"{prefix}.{key}" if prefix else key,
                    "unknown key (known: " + ", ".join(sorted(spec)) + ")",
                )
        out: dict = {}
        for key, (kind, default) in spec.items():
            at = f"{prefix}.{key}" if prefix else key
            if key not in table:
                if default is _REQUIRED:
                    raise self.err(at, "required key is missing")
                out[key] = default
                continue
            out[key] = self.value(table[key], kind, at)
        return out

    def value(self, raw: object, kind: str, at: str) -> object:
        if kind == "str":
            if not isinstance(raw, str):
                raise self.err(at, f"must be {_KINDS[kind]}")
            return raw
        if kind == "int":
            if not isinstance(raw, int) or isinstance(raw, bool):
                raise self.err(at, f"must be {_KINDS[kind]}")
            return raw
        if kind == "bool":
            if not isinstance(raw, bool):
                raise self.err(at, f"must be {_KINDS[kind]}")
            return raw
        if kind == "strlist":
            if not isinstance(raw, list) or not all(isinstance(i, str) for i in raw):
                raise self.err(at, f"must be {_KINDS[kind]}")
            return tuple(raw)
        if kind == "intlist":
            if not isinstance(raw, list) or not all(
                isinstance(i, int) and not isinstance(i, bool) for i in raw
            ):
                raise self.err(at, f"must be {_KINDS[kind]}")
            return tuple(raw)
        if kind == "regex":
            if not isinstance(raw, str):
                raise self.err(at, f"must be {_KINDS[kind]}")
            if raw == "":
                return None
            try:
                return re.compile(raw)
            except re.error as error:
                raise self.err(at, f"bad regular expression {raw!r}: {error}") from error
        raise AssertionError(kind)  # pragma: no cover


def _positive_slots(reader: _Reader, numbers: tuple[int, ...], at: str) -> tuple[int, ...]:
    for number in numbers:
        if number < 1:
            raise reader.err(at, f"slot numbers start at 1, got {number}")
    if len(set(numbers)) != len(numbers):
        raise reader.err(at, "slot numbers must not repeat")
    return numbers


def parse(data: dict, file: Path, root: Path) -> Config:
    """Check the parsed TOML *data* and build the typed ``Config``."""
    rd = _Reader(file)
    top_known = ("project", "slots", "paths", "units", "protected", "tests", "gate", "format",
                "forbid", "checks", "brief_section")
    for key in data:
        if key not in top_known:
            raise rd.err(key, "unknown key (known: " + ", ".join(top_known) + ")")

    if "project" not in data:
        raise rd.err("project", "required table is missing")
    project = rd.check(
        rd.table(data["project"], "project"), "project",
        {"name": ("str", _REQUIRED), "main_branch": ("str", "main")},
    )
    name = project["name"]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name):
        raise rd.err("project.name", f"{name!r} is not a usable name (letters, digits, - _ .)")
    if not project["main_branch"]:
        raise rd.err("project.main_branch", "must not be empty")

    s = rd.check(
        rd.table(data.get("slots", {}), "slots"), "slots",
        {
            "dir": ("str", f"../{name}-slots"),
            "build": ("intlist", (1,)),
            "docs": ("intlist", ()),
            "max_builds": ("int", 1),
            "generated": ("strlist", ()),
        },
    )
    build = _positive_slots(rd, s["build"], "slots.build")
    docs = _positive_slots(rd, s["docs"], "slots.docs")
    both = sorted(set(build) & set(docs))
    if both:
        raise rd.err("slots.docs", f"slot {both[0]} is also in slots.build")
    if s["max_builds"] < 1:
        raise rd.err("slots.max_builds", "must be at least 1")
    slots = Slots(
        dir=(root / s["dir"]).resolve(),
        build=build,
        docs=docs,
        max_builds=s["max_builds"],
        generated=tuple(g.replace("\\", "/").strip("/") + "/" for g in s["generated"]),
    )

    p = rd.check(
        rd.table(data.get("paths", {}), "paths"), "paths",
        {k: ("str", getattr(Paths, k)) for k in Paths.__dataclass_fields__},
    )
    for key, value in p.items():
        if not value:
            raise rd.err(f"paths.{key}", "must not be empty")
        if Path(value).is_absolute():
            raise rd.err(f"paths.{key}", "must be relative to the project root")
    paths = Paths(**{k: v.replace("\\", "/") for k, v in p.items()})

    units: str | None = None
    if "units" in data:
        u = rd.check(
            rd.table(data["units"], "units"), "units", {"pattern": ("str", _REQUIRED)}
        )
        units = u["pattern"].replace("\\", "/")
        if units.count("{unit}") != 1:
            raise rd.err("units.pattern", "must contain {unit} exactly once")

    pr = rd.check(
        rd.table(data.get("protected", {}), "protected"), "protected",
        {"files": ("strlist", ()), "dirs": ("strlist", ()), "goldens": ("strlist", ())},
    )
    protected = Protected(
        files=pr["files"],
        dirs=tuple(d.strip("/") for d in pr["dirs"]),
        goldens=pr["goldens"],
    )

    t = rd.check(
        rd.table(data.get("tests", {}), "tests"), "tests",
        {
            "files": ("strlist", ()),
            "case": ("regex", None),
            "assert": ("regex", None),
            "skip": ("regex", None),
        },
    )
    tests = Tests(files=t["files"], case=t["case"], assert_=t["assert"], skip=t["skip"])

    gates: list[Gate] = []
    raw_gates = data.get("gate", [])
    if not isinstance(raw_gates, list):
        raise rd.err("gate", "must be an array of tables ([[gate]])")
    for index, raw in enumerate(raw_gates):
        at = f"gate[{index}]"
        g = rd.check(
            rd.table(raw, at), at,
            {
                "name": ("str", _REQUIRED),
                "run": ("str", _REQUIRED),
                "when": ("strlist", None),
                "timeout": ("int", 300),
                "docs": ("bool", False),
            },
        )
        if not g["name"]:
            raise rd.err(f"{at}.name", "must not be empty")
        if not g["run"].strip():
            raise rd.err(f"{at}.run", "must not be empty")
        if g["timeout"] < 1:
            raise rd.err(f"{at}.timeout", "must be at least 1 second")
        gates.append(Gate(**g))
    names = [g.name for g in gates]
    for dup in names:
        if names.count(dup) > 1:
            raise rd.err("gate", f"two gates are named {dup!r}")

    formats: list[Format] = []
    raw_formats = data.get("format", [])
    if not isinstance(raw_formats, list):
        raise rd.err("format", "must be an array of tables ([[format]])")
    for index, raw in enumerate(raw_formats):
        at = f"format[{index}]"
        f = rd.check(
            rd.table(raw, at), at, {"files": ("strlist", _REQUIRED), "run": ("str", _REQUIRED)}
        )
        if not f["files"]:
            raise rd.err(f"{at}.files", "must name at least one pattern")
        if not f["run"].strip():
            raise rd.err(f"{at}.run", "must not be empty")
        formats.append(Format(files=f["files"], run=f["run"]))

    forbids: list[Forbid] = []
    raw_forbids = data.get("forbid", [])
    if not isinstance(raw_forbids, list):
        raise rd.err("forbid", "must be an array of tables ([[forbid]])")
    for index, raw in enumerate(raw_forbids):
        at = f"forbid[{index}]"
        fb = rd.check(
            rd.table(raw, at), at,
            {
                "name": ("str", _REQUIRED),
                "pattern": ("regex", _REQUIRED),
                "files": ("strlist", _REQUIRED),
                "except": ("strlist", ()),
            },
        )
        if not fb["name"]:
            raise rd.err(f"{at}.name", "must not be empty")
        if fb["pattern"] is None:
            raise rd.err(f"{at}.pattern", "must not be empty")
        if not fb["files"]:
            raise rd.err(f"{at}.files", "must name at least one pattern")
        forbids.append(Forbid(fb["name"], fb["pattern"], fb["files"], fb["except"]))

    ck = rd.check(
        rd.table(data.get("checks", {}), "checks"), "checks",
        {"docsig": ("bool", False), "min_free_gb": ("int", 3)},
    )
    if ck["min_free_gb"] < 0:
        raise rd.err("checks.min_free_gb", "must not be negative (0 turns the check off)")

    sections: list[BriefSection] = []
    raw_sections = data.get("brief_section", [])
    if not isinstance(raw_sections, list):
        raise rd.err("brief_section", "must be an array of tables ([[brief_section]])")
    for index, raw in enumerate(raw_sections):
        at = f"brief_section[{index}]"
        b = rd.check(
            rd.table(raw, at), at,
            {"heading": ("str", _REQUIRED), "run": ("str", _REQUIRED), "timeout": ("int", 60)},
        )
        if not b["heading"].strip() or "\n" in b["heading"]:
            raise rd.err(f"{at}.heading", "must be one line of text")
        if not b["run"].strip():
            raise rd.err(f"{at}.run", "must not be empty")
        if b["timeout"] < 1:
            raise rd.err(f"{at}.timeout", "must be at least 1 second")
        sections.append(BriefSection(b["heading"].strip().lstrip("#").strip(), b["run"], b["timeout"]))

    for index, gate in enumerate(gates):
        if "{unit}" in gate.run and units is None:
            raise rd.err(f"gate[{index}].run", "uses {unit} but there is no [units] table")

    return Config(
        root=root,
        file=file,
        name=name,
        main_branch=project["main_branch"],
        slots=slots,
        paths=paths,
        units=units,
        protected=protected,
        tests=tests,
        gates=tuple(gates),
        formats=tuple(formats),
        forbids=tuple(forbids),
        checks=Checks(**ck),
        brief_sections=tuple(sections),
    )


def load_file(file: str | os.PathLike[str]) -> Config:
    """Read and check one settings file; its folder is the project root."""
    path = Path(file).resolve()
    try:
        with open(path, "rb") as handle:
            data = tomllib.load(handle)
    except FileNotFoundError as error:
        raise ConfigError(f"{path}: file not found") from error
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: not valid TOML: {error}") from error
    except OSError as error:
        raise ConfigError(f"{path}: cannot read: {error}") from error
    return parse(data, path, path.parent)


def load(
    explicit: str | os.PathLike[str] | None = None,
    start: str | os.PathLike[str] | None = None,
) -> Config:
    """The checked settings of the project found as ``resolve_root`` says."""
    return load_file(resolve_root(explicit, start) / CONFIG_NAME)


def load_if_present(start: str | os.PathLike[str] | None = None) -> Config | None:
    """For hooks: ``None`` when no parent of *start* holds a settings file.

    A settings file that exists but is wrong still raises ``ConfigError``.
    """
    root = discover(start)
    return None if root is None else load_file(root / CONFIG_NAME)


# -- file patterns ---------------------------------------------------------

_WINDOWS = os.name == "nt"


def glob_regex(pattern: str) -> re.Pattern[str]:
    """A glob anchored at the project root: ``*`` and ``?`` stay inside one
    folder name, ``**/`` is any number of folders (also none), ``**`` at the
    end is anything below. Case-insensitive on Windows."""
    pattern = pattern.replace("\\", "/")
    out: list[str] = []
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif ch == "*":
            out.append("[^/]*")
            i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        elif ch == "[":
            end = pattern.find("]", i + 1)
            if end == -1:
                out.append(re.escape(ch))
                i += 1
            else:
                body = pattern[i + 1 : end]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append("[" + body.replace("\\", "\\\\") + "]")
                i = end + 1
        else:
            out.append(re.escape(ch))
            i += 1
    return re.compile("".join(out) + r"\Z", re.IGNORECASE if _WINDOWS else 0)


def glob_match(pattern: str, rel: str) -> bool:
    """Does the root-relative path *rel* match *pattern*?"""
    return glob_regex(pattern).match(rel.replace("\\", "/")) is not None


def any_glob(patterns: tuple[str, ...] | list[str], rel: str) -> str | None:
    """The first pattern in *patterns* that matches *rel*, else ``None``."""
    for pattern in patterns:
        if glob_match(pattern, rel):
            return pattern
    return None


def split_command(text: str) -> list[str]:
    """Split on spaces; "..." or '...' group (and are dropped); a backslash is
    an ordinary character, so Windows paths survive."""
    args: list[str] = []
    current: list[str] = []
    started = False
    quote = ""
    for char in text:
        if quote:
            if char == quote:
                quote = ""
            else:
                current.append(char)
        elif char in "\"'":
            quote = char
            started = True
        elif char.isspace():
            if started or current:
                args.append("".join(current))
                current, started = [], False
        else:
            current.append(char)
    if quote:
        raise ValueError(f"cannot parse command {text!r}: unbalanced {quote}")
    if started or current:
        args.append("".join(current))
    return args


def unit_regex(pattern: str) -> re.Pattern[str]:
    """Match a path under a unit folder; group ``unit`` is the unit's name."""
    head, _, tail = pattern.partition("{unit}")
    return re.compile(
        re.escape(head) + r"(?P<unit>[^/]+)" + re.escape(tail) + r"(?:/|\Z)",
        re.IGNORECASE if _WINDOWS else 0,
    )


if __name__ == "__main__":  # a quick check of the project the current folder is in
    import sys

    try:
        print(f"ok: {load().file}")
    except ConfigError as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(2)
