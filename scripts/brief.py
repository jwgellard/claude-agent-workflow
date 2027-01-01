#!/usr/bin/env python3
"""Brief skeleton generator for the agent-team loop.

Turns ``<tasks>/<ID>.md`` into the `docs/TEMPLATES.md` §1 skeleton. It selects
the task's *current contract* -- the last Exact contract/Re-contract section
plus every Contract amendment after it, or the base sections when there is
none -- and points at Behaviour and Test by line range, copying only the
Interface byte-exact. Every project fact (task folder, units, gates, protected
paths) comes from ``agent-workflow.toml`` through ``workflow_config``. Stdlib
only; no network.

Usage:
    python brief.py ID [--out PATH] [--json]

Exit 0 on success, 2 on a usage error, a bad settings file or a missing task
file (`no-task`). --json prints one object instead of the brief, describing
every `##` section.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import recall  # noqa: E402  (sibling module, same checkout)
import workflow_config  # noqa: E402

HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t]*$")
DATE_RE = re.compile(r"\s*[—–]\s*\d{4}-\d{2}-\d{2}\s*\(UTC\).*$", re.IGNORECASE)
# A numbered or lettered prefix: `2. `, `B§14. `, `C§8.7 `.
PREFIX_RE = re.compile(r"^(?:[a-z]?§?[0-9]+(?:\.[0-9]+)*[.)]?\s+)+")
TITLE_ID_RE_TEMPLATE = r"^{id}\b[ \t]*[—–-][ \t]*(.*)$"
INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
PATH_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.+/\[\]{},*?-]+$")
FILE_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,8}$")
TOKEN_RE = re.compile(r"[A-Za-z0-9_.+/\[\]{},*?-]+")

BASE_SECTIONS = (
    "task",
    "crate(s)",
    "unit(s)",
    "purpose",
    "interface",
    "behaviour",
    "constraints",
    "test",
    "definition of done",
    "out of scope",
    "read first",
)

EXACT_PREFIXES = ("exact contract", "re-contract")
AMENDMENT_PREFIXES = ("contract amendment", "amendment")

# Decision-shaped base sections (A0-3b). Deliberately narrow: after prefix
# stripping, a heading is contract only when its normalised name is exactly
# `decision`, or starts with one of these tails. `Decisions — 2026-10-05 (UTC)`,
# `Decisions (D19–D26)` and `Amendment decisions …` stay history.
DECISION_PREFIXES = ("decisions this contract makes", "what must not change")

# Commands found in the contract's fences count as acceptance commands when
# they start with one of these, or with the first word of one of the
# project's gate commands.
ACCEPT_PREFIXES = ("python ", "python3 ", "bash ", "pwsh ", "sh ")

REPORT_TEXT = (
    "Reply in this format, at most 40 lines:\n"
    "Status: done | partial | blocked · Summary · Files changed · Acceptance (each command, its last line) ·\n"
    "Contract coverage (each numbered Behaviour item and its test) · Readings (what the contract left open,\n"
    "and your answer) · Deviations from this brief · Issues hit · Questions for the manager."
)

FIXED_SECTIONS = [
    ("Goal", "<MANAGER: goal>"),
    ("Files you own", "<MANAGER: files you own>"),
    ("Example to follow (follow-on tasks)", "<MANAGER: example to follow>"),
    ("Out of scope", "<MANAGER: out of scope>"),
    ("Size budget", "<MANAGER: size budget>"),
]


# --------------------------------------------------------------------------
# classification


def normalize_heading(text: str) -> str:
    """Lowercase a heading, dropping a trailing `— <date> (UTC)` and a colon tail."""
    norm = text.strip()
    norm = DATE_RE.sub("", norm)
    norm = norm.split(":", 1)[0]
    return norm.strip().lower()


def _strip_prefix(norm: str) -> str:
    """Drop a leading `2. `, `B§14. ` or `C§8.7 ` prefix from a normalised name."""
    return PREFIX_RE.sub("", norm).strip()


def _matches_base(name: str, base: str) -> bool:
    """True when `name` is `base`, or starts with it as a whole word.

    The rest of the name must be empty or start with a non-alphanumeric
    delimiter (` `, `(`, `—`, `:`, `/`, …), so `Tasks` is not the `Task`
    base section but `Behaviour / suites` (tasks/T018c.md:37) is the
    `Behaviour` one. `Test` alone also accepts a plain plural: `Tests`,
    `Tests (…)`.
    """
    if not name.startswith(base):
        return False
    rest = name[len(base):]
    if rest == "" or not rest[0].isalnum():
        return True
    return base == "test" and rest.startswith("s")


def _starts_with_base(name: str) -> bool:
    return any(_matches_base(name, base) for base in BASE_SECTIONS)


def _decision_name(text: str) -> str:
    """A decision-relevant normalised name that keeps any date/parenthetical
    suffix, so dated `Decisions — 2026-…` headings stay distinguishable from
    the bare `Decisions` base section (which is contract)."""
    norm = text.strip()
    norm = norm.split(":", 1)[0]
    norm = PREFIX_RE.sub("", norm).strip()
    return norm.lower()


def _is_decision_base(name: str) -> bool:
    """True for the decision-shaped base sections (`tasks/T097.md:44`, `:63`).

    `name` is the date-stripped normalised name; the bare-word check uses the
    raw heading text passed separately, so this helper is only a fallback.
    """
    return name == "decision" or name.startswith(DECISION_PREFIXES)


def classify_heading(text: str) -> str:
    """`contract` or `history` for one `##` heading, per the A0-5 rules."""
    norm = _strip_prefix(normalize_heading(text))
    if norm.startswith("amendment decisions"):
        return "history"
    if norm.startswith(EXACT_PREFIXES) or norm.startswith("contract amendment"):
        return "contract"
    if norm.startswith("amendment"):
        return "contract"
    if _starts_with_base(norm):
        return "contract"
    decision = _decision_name(text)
    if decision == "decision" or decision == "decisions" or decision.startswith(DECISION_PREFIXES):
        return "contract"
    return "history"


def is_exact(text: str) -> bool:
    return _strip_prefix(normalize_heading(text)).startswith(EXACT_PREFIXES)


def is_amendment(text: str) -> bool:
    norm = _strip_prefix(normalize_heading(text))
    if norm.startswith("amendment decisions"):
        return False
    return norm.startswith(AMENDMENT_PREFIXES)


def select_current(sections: list[dict]) -> list[dict]:
    """The current contract: the last Exact/Re-contract plus later amendments."""
    exact = [index for index, section in enumerate(sections) if is_exact(section["text"])]
    if exact:
        start = exact[-1]
        current = [sections[start]]
        current += [s for s in sections[start + 1 :] if is_amendment(s["text"])]
        return current
    return [s for s in sections if classify_heading(s["text"]) == "contract"]


# --------------------------------------------------------------------------
# structure


def parse(text: str) -> tuple[list[dict], list[dict], int]:
    """Return (all headings, level-2 sections, total line count) with offsets."""
    raw_lines = text.split("\n")
    offsets = [0]
    for raw in raw_lines:
        offsets.append(offsets[-1] + len(raw) + 1)
    total_lines = len(raw_lines) - 1 if raw_lines and raw_lines[-1] == "" else len(raw_lines)

    headings: list[dict] = []
    inside_fence = False
    for index, raw in enumerate(raw_lines):
        line = raw.rstrip("\r")
        if line.strip().startswith("```") or line.strip().startswith("~~~"):
            inside_fence = not inside_fence
            continue
        if inside_fence:
            continue
        match = HEADING_RE.match(line)
        if not match:
            continue
        headings.append(
            {
                "level": len(match.group(1)),
                "text": match.group(2).strip(),
                "line": index + 1,
                "start": offsets[index],
                "body": min(offsets[index] + len(raw) + 1, len(text)),
                "end": len(text),
            }
        )
    for first in range(len(headings)):
        end = len(text)
        end_line = total_lines
        for later in range(first + 1, len(headings)):
            if headings[later]["level"] <= headings[first]["level"]:
                end = headings[later]["start"]
                end_line = headings[later]["line"] - 1
                break
        headings[first]["end"] = end
        headings[first]["end_line"] = end_line

    sections = [heading for heading in headings if heading["level"] == 2]
    return headings, sections, total_lines


def extract_title(text: str, task_id: str) -> str:
    pattern = re.compile(TITLE_ID_RE_TEMPLATE.format(id=re.escape(task_id)), re.IGNORECASE)
    inside_fence = False
    for raw in text.split("\n"):
        line = raw.rstrip("\r")
        if line.strip().startswith("```") or line.strip().startswith("~~~"):
            inside_fence = not inside_fence
            continue
        if inside_fence:
            continue
        match = HEADING_RE.match(line)
        if not match:
            continue
        heading = match.group(2).strip()
        titled = pattern.match(heading)
        title = titled.group(1).strip() if titled else heading
        return re.sub(rf"^{re.escape(task_id)}\s*[·:—–-]\s*", "", title, flags=re.IGNORECASE)
    return task_id


def known_units(cfg: workflow_config.Config) -> list[str]:
    """Names of the unit folders that exist (``[units] pattern``), sorted."""
    if cfg.units is None:
        return []
    head, _, tail = cfg.units.partition("{unit}")
    base = cfg.root / head if head else cfg.root
    try:
        entries = sorted(entry.name for entry in base.iterdir() if entry.is_dir())
    except OSError:
        return []
    return [name for name in entries if (cfg.root / (head + name + tail)).is_dir()]


def extract_units(cfg: workflow_config.Config, text: str, sections: list[dict]) -> list[str]:
    """The units a contract names: in its Task and Unit(s) sections, a path
    that matches ``[units] pattern`` or a backticked name of a unit folder
    that exists. Empty when the project has no ``[units]`` table."""
    if cfg.units is None:
        return []
    matcher = workflow_config.unit_regex(cfg.units)
    known = set(known_units(cfg))
    found: dict[str, int] = {}
    for section in sections:
        name = _strip_prefix(normalize_heading(section["text"]))
        if not name.startswith(("task", "crate(s)", "unit(s)", "units")):
            continue
        body = text[section["body"] : section["end"]]
        offset = section["body"]
        for hit in TOKEN_RE.finditer(body):
            found_unit = matcher.match(hit.group(0).rstrip(".,"))
            if found_unit:
                found.setdefault(found_unit.group("unit"), offset + hit.start())
        for hit in INLINE_CODE_RE.finditer(body):
            if hit.group(1).strip() in known:
                found.setdefault(hit.group(1).strip(), offset + hit.start())
    names = sorted(found, key=found.__getitem__)
    return names


def _looks_like_path(token: str) -> bool:
    token = token.strip()
    if not token or any(char.isspace() for char in token):
        return False
    if not PATH_TOKEN_RE.match(token):
        return False
    return "/" in token or FILE_EXT_RE.search(token) is not None


def _expand_braces(token: str) -> list[str]:
    """Expand the first `{a,b}` group of `token`, recursively."""
    start = token.find("{")
    end = token.find("}", start + 1) if start != -1 else -1
    if end == -1:
        return [token]
    expanded: list[str] = []
    for option in token[start + 1 : end].split(","):
        expanded.extend(_expand_braces(token[:start] + option + token[end + 1 :]))
    return expanded


def _owns_headings(headings: list[dict], current: list[dict]) -> list[dict]:
    """`Owns` / `Files you own` / `Files` headings (levels 2 to 4) in the
    current contract, or at the top level of the task file."""
    found: list[dict] = []
    for heading in headings:
        if heading["level"] not in (2, 3, 4):
            continue
        name = _strip_prefix(normalize_heading(heading["text"]))
        if not (name.startswith(("owns", "files you own")) or name in ("files", "file(s)")):
            continue
        inside = any(
            section["start"] <= heading["start"] < section["end"]
            for section in current
        )
        if heading["level"] == 2 or inside:
            found.append(heading)
    return found


def contract_files(text: str, headings: list[dict], current: list[dict]) -> list[str]:
    """Paths and globs the contract itself lists under its Owns headings
    (inline code and fenced lines), brace groups expanded, in file order."""
    paths: list[str] = []

    def add(token: str) -> None:
        if _looks_like_path(token):
            for path in _expand_braces(token.strip()):
                if path not in paths:
                    paths.append(path)

    for heading in _owns_headings(headings, current):
        inside_fence = False
        for raw in text[heading["body"] : heading["end"]].split("\n"):
            stripped = raw.strip()
            if stripped.startswith(("```", "~~~")):
                inside_fence = not inside_fence
                continue
            if inside_fence:
                words = stripped.split()
                token = words[0] if words else ""
                add(token.lstrip("-*").strip("`"))
                continue
            for span in INLINE_CODE_RE.findall(raw):
                add(span)
    return paths


def files_you_own(
    cfg: workflow_config.Config,
    task_id: str,
    units: list[str],
    listed: list[str],
) -> str:
    """The `## Files you own` body. Bullets stay in the shape
    ``verify_task.parse_brief`` reads: a backticked path or glob each."""
    bullets: list[str] = []
    for unit in units:
        bullets.append(f"- `{cfg.units.replace('{unit}', unit)}/**`")
    for path in listed:
        if not any(workflow_config.glob_match(bullet[3:-1], path) for bullet in bullets):
            bullets.append(f"- `{path}`")
    task_file = f"{cfg.paths.tasks}/{task_id}.md"
    lines = [] if bullets else [FIXED_SECTIONS[1][1]]
    lines += bullets
    lines.append(f"- `{task_file}` (the completion record section only)")
    lines.append("Anything else fails the scope check. Ask instead.")
    return "\n".join(lines)


def _section_interface(text: str, headings: list[dict], section: dict) -> tuple[dict, str] | None:
    if "interface" in normalize_heading(section["text"]):
        return section, text[section["body"] : section["end"]]
    for heading in headings:
        if heading["level"] in (3, 4) and section["start"] <= heading["start"] < section["end"]:
            if "interface" in normalize_heading(heading["text"]):
                return heading, text[heading["body"] : heading["end"]]
    return None


def build_interface(text: str, headings: list[dict], current: list[dict]) -> str:
    found_index = None
    content = None
    for index, section in enumerate(current):
        found = _section_interface(text, headings, section)
        if found is not None:
            found_index, content = index, found[1]
            break
    if content is None:
        return "<MANAGER: no Interface section found>"
    parts = [content]
    for section in current[found_index + 1 :]:
        # Only an amendment may revise the Interface; a later base section
        # (e.g. `## Behaviour … (V Interface)`) must not be appended.
        if not is_amendment(section["text"]):
            continue
        found = _section_interface(text, headings, section)
        if found is None:
            continue
        if not parts[-1].endswith("\n"):
            parts.append("\n")
        parts.append(f"From {section['text']}:\n")
        parts.append(found[1])
    return "".join(parts)


def _is_test_or_dod(text: str) -> bool:
    name = _strip_prefix(normalize_heading(text))
    return _matches_base(name, "test") or _matches_base(name, "definition of done")


def _scope_headings(section: dict, headings: list[dict]) -> list[dict]:
    """`section` followed by every heading nested inside it, in document order."""
    return [section] + [
        heading
        for heading in headings
        if heading["level"] > section["level"]
        and section["start"] <= heading["start"] < section["end"]
    ]


def acceptance_headings(section: dict, headings: list[dict]) -> list[dict]:
    """The subsections of `section` whose fenced blocks carry its commands.

    A `Test`/`Tests` or `Definition of done` subsection counts at any level
    and with any numbered/lettered prefix, and so does every heading nested
    inside one, because the commands sit in the deepest fence:
    `#### C§8.7 Commands` under `### C§8. Tests (`tasks/T023c.md`).
    """
    levels: list[int] = []
    found: list[dict] = []
    for heading in _scope_headings(section, headings):
        while levels and heading["level"] <= levels[-1]:
            levels.pop()
        if _is_test_or_dod(heading["text"]):
            levels.append(heading["level"])
        if levels:
            found.append(heading)
    return found


def _fenced_lines(body: str) -> list[str]:
    inside = False
    lines: list[str] = []
    for raw in body.split("\n"):
        line = raw.rstrip("\r")
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            inside = not inside
            continue
        if inside:
            lines.append(stripped)
    return lines


def gate_lines(cfg: workflow_config.Config, units: list[str]) -> list[str]:
    """One ``gate <name>: <command>`` line per project gate, in order. A
    command naming ``{unit}`` is filled in for each unit the contract names;
    with none it keeps the placeholder."""
    lines: list[str] = []
    for gate in cfg.gates:
        gate = dataclasses.replace(gate, run=gate.run.replace("{python}", "python"))
        if "{unit}" in gate.run and units:
            for unit in units:
                lines.append(f"gate {gate.name}: {gate.run.replace('{unit}', unit)}")
        else:
            lines.append(f"gate {gate.name}: {gate.run}")
    return lines


def extract_acceptance(
    text: str,
    headings: list[dict],
    current: list[dict],
    cfg: workflow_config.Config,
    units: list[str],
) -> str:
    """The project's gates, then the commands the contract's Test and
    Definition-of-done fences carry."""
    commands = gate_lines(cfg, units)
    runs = {line.split(": ", 1)[1] for line in commands}
    prefixes = ACCEPT_PREFIXES + tuple(
        gate.run.split()[0] + " " for gate in cfg.gates if gate.run.split()
    )
    found: list[str] = []
    for section in current:
        for heading in acceptance_headings(section, headings):
            for line in _fenced_lines(text[heading["body"] : heading["end"]]):
                if line.startswith(prefixes) and line not in found and line not in runs:
                    found.append(line)
    commands += found
    if not commands:
        commands = ["<MANAGER: acceptance commands>"]
    body = "\n".join(f"- {command}" for command in commands)
    return (
        body
        + "\nPassing the tests that exist is not done. Done is the contract's "
        "Behaviour, with a\ntest for each numbered item."
    )


def section_reference(task_id: str, section: dict, tasks_dir: str = "tasks") -> str:
    return (
        f'{tasks_dir}/{task_id}.md §"{section["text"]}" '
        f'(lines {section["line"]}–{section["end_line"]})'
    )


# --------------------------------------------------------------------------
# build


def stop_text(cfg: workflow_config.Config) -> str:
    """The hard-stop list, built from the project's settings."""
    protected = [workflow_config.CONFIG_NAME]
    protected += [p for p in cfg.protected.files if p not in protected]
    protected += [f"{d}/" for d in cfg.protected.dirs]
    conditions = ["the contract is ambiguous"]
    conditions.append(
        "a second unit is needed" if cfg.units else "a file outside Files you own is needed"
    )
    conditions.append("a dependency is missing")
    if cfg.protected.goldens:
        conditions.append("a golden would change that Permissions does not grant (" + ", ".join(cfg.protected.goldens) + ")")
    conditions.append("a test would have to be weakened")
    conditions.append("an edit to a protected path (" + ", ".join(protected) + ")")
    return " · ".join(conditions) + "."


def section_body(text: str, name: str) -> str | None:
    """The body of the task file's last ``## <name>`` section, else ``None``."""
    found: list[str] | None = None
    inside = in_fence = False
    for raw in text.splitlines():
        if raw.strip().startswith(("```", "~~~")):
            in_fence = not in_fence
        elif not in_fence and re.match(r"#{1,2} ", raw):
            inside = raw.startswith("## ") and raw[3:].strip().lower() == name.lower()
            if inside:
                found = []
            continue
        if inside and found is not None:
            found.append(raw)
    return ("\n".join(found).strip() or None) if found is not None else None


def project_section(section: workflow_config.BriefSection, task_id: str,
                    cfg: workflow_config.Config) -> list[str]:
    """The heading and body of one ``[[brief_section]]``: its command's output.
    A command that fails, hangs or prints nothing says so in one line; an
    extra section never costs the project its brief."""
    task_file = str(cfg.path(f"{cfg.paths.tasks}/{task_id}.md"))
    fill = {
        "{python}": sys.executable,
        "{scripts}": os.path.dirname(os.path.abspath(__file__)),
        "{task_file}": task_file,
        "{task}": task_id,
    }
    env = {**os.environ, workflow_config.ENV_REPO: str(cfg.root), "PYTHONIOENCODING": "utf-8"}
    try:
        args = workflow_config.split_command(section.run)
        for name, value in fill.items():
            args = [arg.replace(name, value) for arg in args]
        proc = subprocess.run(
            args, cwd=str(cfg.root), env=env, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=section.timeout,
        )
    except subprocess.TimeoutExpired:
        body = f"Not available: the command ran over {section.timeout} s."
    except (OSError, ValueError) as error:
        body = f"Not available: {error}"
    else:
        body = proc.stdout.strip("\r\n")
        if proc.returncode != 0:
            why = (proc.stderr.strip().splitlines() or ["no message"])[-1]
            body = f"Not available: the command exited {proc.returncode}: {why}"
        elif not body.strip():
            body = "Nothing found."
    return [f"## {section.heading}", body, ""]


def build(task_id: str, text: str, cfg: workflow_config.Config) -> tuple[str, dict]:
    root = str(cfg.root)
    tasks_dir = cfg.paths.tasks
    headings, sections, _ = parse(text)
    current = select_current(sections)
    current_lines = {section["line"] for section in current}
    units = extract_units(cfg, text, sections)
    title = extract_title(text, task_id)

    route = (
        f"Route: <MANAGER: role> on <MANAGER: model> · Slot <MANAGER> · "
        f"Branch task/{task_id}-<MANAGER: slug> · Attempt 1"
    )
    references = " and ".join(
        section_reference(task_id, section, tasks_dir) for section in current
    )
    contract = f"Contract: {references}. The contract wins over this brief."

    listed = contract_files(text, headings, current)
    owned = files_you_own(cfg, task_id, units, listed)

    read_first = []
    instruction_files = ("AGENTS.md", "CLAUDE.md")
    read_first += [f"- {name}" for name in instruction_files if (cfg.root / name).is_file()]
    for unit in units:
        folder = cfg.units.replace("{unit}", unit)
        read_first += [
            f"- {folder}/{name}"
            for name in instruction_files
            if (cfg.root / folder / name).is_file()
        ]
    read_first += [f"- {section_reference(task_id, section, tasks_dir)}" for section in current]

    interface = build_interface(text, headings, current)

    # Title words, deduplicated case-insensitively: `Zebra zebra` must score
    # like `zebra` in recall, not double it.
    title_words: list[str] = []
    seen: set[str] = set()
    for word in re.findall(r"[0-9A-Za-z_]+", title):
        key = word.lower()
        if key in seen:
            continue
        seen.add(key)
        title_words.append(word)
    related_lines = [recall.format_hit(hit) for hit in recall.search(title_words, root)[:10]]
    related = "\n".join(related_lines) if related_lines else "None found."

    acceptance = extract_acceptance(text, headings, current, cfg, units)

    blocks: list[str] = [
        f"# Brief — {task_id} · {title}",
        route,
        contract,
        "",
        "## Goal",
        FIXED_SECTIONS[0][1],
        "",
        "## Files you own",
        owned,
        "",
        "## Read first, and nothing else unless you must",
        "\n".join(read_first),
        "",
        "## Interface",
        interface.rstrip("\n") if interface.endswith("\n") else interface,
        "",
        "## Example to follow (follow-on tasks)",
        FIXED_SECTIONS[2][1],
        "",
        "## Related memory",
        related,
        "",
        "## Acceptance — your stopping condition",
        acceptance,
        "",
        "## Out of scope",
        section_body(text, "Out of scope") or FIXED_SECTIONS[3][1],
        "",
        "## Stop and report instead of working around if",
        stop_text(cfg),
        "",
        "## Size budget",
        FIXED_SECTIONS[4][1],
        "",
        "## Commit",
        f"`git add` your files and commit once as `{task_id}: <summary>`. Never push, merge,\n"
        "rebase or switch branches.",
        "",
        "## Report",
        REPORT_TEXT,
    ]
    at = blocks.index("## Example to follow (follow-on tasks)")
    blocks[at:at] = [
        line for section in cfg.brief_sections for line in project_section(section, task_id, cfg)
    ]
    permissions = section_body(text, "Permissions")
    if permissions:  # `- goldens: <path>` / `- protected: <path>`, read by verify_task.py
        at = blocks.index("## Read first, and nothing else unless you must")
        blocks[at:at] = ["## Permissions", permissions, ""]
    brief = "\n".join(blocks) + "\n"

    document = {
        "tool": "brief",
        "version": 1,
        "task": task_id,
        "sections": [
            {
                "heading": section["text"],
                "start": section["line"],
                "end": section["end_line"],
                "kind": classify_heading(section["text"]),
                "current": section["line"] in current_lines,
            }
            for section in sections
        ],
        "bytes_in": len(text.encode("utf-8")),
        "bytes_out": len(brief.encode("utf-8")),
        "units": units,
    }
    return brief, document


# --------------------------------------------------------------------------
# driver


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="brief.py",
        description="Write the TEMPLATES §1 brief skeleton for a task; exit 0 or 2.",
    )
    parser.add_argument("task", metavar="ID", help="the task ID, e.g. T023b")
    parser.add_argument("--out", metavar="PATH", help="write the brief to PATH instead of stdout")
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    task_id = args.task
    try:
        cfg = workflow_config.load()
    except workflow_config.ConfigError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    path = str(cfg.path(f"{cfg.paths.tasks}/{task_id}.md"))
    if not os.path.isfile(path):
        if args.json:
            print(
                json.dumps(
                    {
                        "tool": "brief",
                        "version": 1,
                        "task": task_id,
                        "error": "no-task",
                        "sections": [],
                        "bytes_in": 0,
                        "bytes_out": 0,
                    }
                )
            )
        else:
            print("no-task")
        return 2

    with open(path, encoding="utf-8", newline="") as handle:
        text = handle.read()

    try:
        brief, document = build(task_id, text, cfg)
    except recall.UsageError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="") as handle:
            handle.write(brief)
    if args.json:
        print(json.dumps(document))
    elif not args.out:
        sys.stdout.write(brief)
    return 0


if __name__ == "__main__":
    sys.exit(main())
