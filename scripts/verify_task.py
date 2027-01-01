#!/usr/bin/env python3
"""Worker-result verifier for the agent-team loop.

Checks one worker's branch in a slot against its brief and the project's
settings file, prints a verdict-first result of at most 40 lines, and exits 0
(pass), 1 (a check failed) or 2 (usage or infrastructure). Git inspection is
read-only. Configured gates can modify the slot. Every
project fact (gates, protected files, goldens, test patterns, forbidden
patterns, units, doc slots) comes from ``agent-workflow.toml``, see CONFIGURATION.md.

Usage:
    python verify_task.py ID --slot PATH [--brief PATH]
        [--base REF] [--skip NAME[,NAME...]] [--json] [--full]

Options:
    --slot PATH    the worktree to inspect (required)
    --brief PATH   the brief to parse; default <slot>/BRIEF.md, or
                   <runs>/briefs/<ID>.md when the slot's brief names another task
    --base REF     the changed-set base; default the merge-base of HEAD and
                   origin/<main_branch> in the slot
    --skip NAMES   comma-separated checks to report as skipped
    --json         print exactly one JSON object instead of the text report
    --full         lift the 12-line per-check and 40-line total caps

The settings are read from the PROJECT ROOT, never from the slot's copy:
``$AW_REPO``, else the main worktree of the slot. ``agent-workflow.toml`` is
itself protected, so a worker cannot loosen its own gates.

Checks, in order:
  scope      every changed file is owned by the brief
  gates      the ``[[gate]]`` commands, in order, in the slot (see below)
  doc-only   in a docs slot, no changed file belongs to a code gate
  protected  ``[protected] files/dirs`` and the settings file need a ``protected:`` grant
  goldens    ``[protected] goldens`` need a ``goldens:`` grant
  weakening  ``[tests]``: a changed test file lost cases or asserts, or gained skips
  forbid     ``[[forbid]]`` patterns on ADDED lines
  docsig     only with ``[checks] docsig = true``: signed agent-log entries

Gates run with the slot as the working directory, no shell, output captured,
each with its own timeout (the whole process tree is killed). The command is
split on spaces; ``"..."`` or ``'...'`` group; a backslash is just a
character, so Windows paths survive. A gate runs only if its ``when`` globs
match a changed file that still exists (no ``when``: always). Placeholders:
    {files}   all matching existing changed files, as separate arguments
              (must be a whole argument)
    {file}    run once per matching file
    {unit}    run once per owned unit (``[units] pattern``)
    {python}  this Python    {scripts}  the folder holding this script
Every failing gate is reported, with its seconds. A command that cannot start
is exit 2, so is a disk with less than ``[checks] min_free_gb`` free. In a docs
slot (a number in ``[slots] docs``, or a brief ``Route:`` line saying
``doc-only``) only gates with ``docs = true`` run. Gates also see
``AW_BASE`` (the changed-set base). ``$AW_TODAY`` pins the date for docsig.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time

import workflow_config as wc

CHECKS = [
    "scope",
    "gates",
    "doc-only",
    "protected",
    "goldens",
    "weakening",
    "forbid",
    "docsig",
]

TOTAL = len(CHECKS)
SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__)).replace("\\", "/")
DETAIL_CAP = 20


class UsageError(Exception):
    """A condition that makes the tool exit 2 with a diagnostic."""


class InfraError(Exception):
    """A gate that could not be started, or a full disk, exits 2 too."""


# --------------------------------------------------------------------------
# brief


def _looks_like_path(token: str) -> bool:
    """A backticked token that reads as a path or glob, not prose or code."""
    return bool(token) and any(char in token for char in "/*?.")


# A writer may leave a sentence's punctuation inside the backticks
# ("`src/a/b.txt.`") or put the note in them too ("`path (new)`");
# neither belongs to the path. Globs keep `*`, `?` and a trailing `/`.
_PATH_EDGES = "()[]{}<>,;:!?'\"`"


def _path_token(span: str) -> str:
    """The path a backticked span names, without note prose or punctuation.

    Only the span's first whitespace-separated token can be a path: a note
    after it, inside or outside the backticks, never becomes part of the
    path or hides it. Edge punctuation is dropped, but ``*``, ``?`` and a
    trailing ``/`` stay because they are glob syntax.
    """
    parts = span.split()
    if not parts:
        return ""
    token = parts[0].strip(_PATH_EDGES)
    while token and token[-1] in ".,;:!":
        token = token[:-1]
    cut = re.search(r":(?=\s|$)", token)
    if cut:
        token = token[: cut.start()]
    return token


def parse_brief(text: str) -> tuple[list[str], list[str], list[str]]:
    """Return (owned, protected grants, goldens grants) from a brief.

    A ``## Files you own`` bullet owns every backticked path or glob in it,
    so a bullet may list several paths. A note after a path — in parentheses,
    after a semicolon, or in the same code span — never changes the path. A
    bullet with no backticks keeps the first-token rule, cut at the first
    ``: `` or end.
    """
    owned: list[str] = []
    protected: list[str] = []
    goldens: list[str] = []
    section: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("## "):
            heading = line[3:].strip().lower()
            if heading.startswith("files you own"):
                section = "own"
            elif heading.startswith("permissions"):
                section = "perm"
            else:
                section = None
            continue
        if section is None or not line.startswith("- "):
            continue
        content = line[2:].strip()
        if not content:
            continue
        if section == "own":
            spans = re.findall(r"`([^`]*)`", content)
            if spans:
                for span in spans:
                    token = _path_token(span)
                    if token and _looks_like_path(token):
                        owned.append(token)
            else:
                token = content.split()[0].replace("`", "")
                cut = re.search(r":(?=\s|$)", token)
                if cut:
                    token = token[: cut.start()]
                if token:
                    owned.append(token)
        else:
            grant = re.match(r"(protected|goldens)\s*:\s*(\S+)", content)
            if grant:
                path = grant.group(2).replace("`", "")
                (protected if grant.group(1) == "protected" else goldens).append(path)
    return owned, protected, goldens



def owned_units(owned: list[str], slot: str, pattern: str | None) -> list[str]:
    """Each concrete unit folder an owned glob covers (``[units] pattern``)."""
    if not pattern:
        return []
    segments = pattern.split("/")
    index = next(i for i, seg in enumerate(segments) if "{unit}" in seg)
    rx = wc.unit_regex(pattern)
    names: set[str] = set()
    for glob in owned:
        parts = glob.replace("\\", "/").split("/")
        if len(parts) <= index:
            continue
        head = parts[:index]
        if "*" in parts[index] or "?" in parts[index]:
            base = os.path.join(slot, *head) if head else slot
            if not os.path.isdir(base):
                continue
            candidates = [
                "/".join([*head, entry])
                for entry in os.listdir(base)
                if os.path.isdir(os.path.join(base, entry))
                and wc.glob_match("/".join([*head, parts[index]]), "/".join([*head, entry]))
            ]
        else:
            candidates = ["/".join(parts[: index + 1])]
        for candidate in candidates:
            found = rx.match("/".join([candidate, *segments[index + 1 :]]))
            if found:
                names.add(found.group("unit"))
    return sorted(names)


# --------------------------------------------------------------------------
# git


def run_git(slot: str, args: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", "-C", slot, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as error:  # pragma: no cover - git is a prerequisite
        raise UsageError(f"cannot run git: {error}") from error


def is_worktree(slot: str) -> bool:
    result = run_git(slot, ["rev-parse", "--is-inside-work-tree"])
    return result.returncode == 0 and result.stdout.strip() == "true"


def resolve_base(slot: str, given: str | None, main_branch: str) -> str:
    if given:
        result = run_git(slot, ["rev-parse", "--verify", "--quiet", f"{given}^{{commit}}"])
        if result.returncode != 0:
            raise UsageError(f"unknown base ref: {given}")
        return given
    result = run_git(slot, ["merge-base", "HEAD", f"origin/{main_branch}"])
    if result.returncode != 0 or not result.stdout.strip():
        raise UsageError(f"cannot resolve base: git merge-base HEAD origin/{main_branch} failed")
    return result.stdout.strip()


def _numstat(slot: str, args: list[str]) -> list[tuple[int, int, str]]:
    result = run_git(slot, ["diff", "--no-renames", "--numstat", *args])
    rows: list[tuple[int, int, str]] = []
    for line in result.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        added = int(parts[0]) if parts[0] != "-" else 0
        deleted = int(parts[1]) if parts[1] != "-" else 0
        rows.append((added, deleted, "\t".join(parts[2:])))
    return rows


def commit_range_base(slot: str, base: str) -> str:
    """The tree to diff HEAD against for the ``base..HEAD`` commit range.

    ``base..HEAD`` is the commits reachable from HEAD and not base; when base
    has moved ahead of the branch, that set is empty, so diffing ``base HEAD``
    directly would report base's own commits as changes. The merge-base is the
    fork point and yields exactly the branch's own commits.
    """
    result = run_git(slot, ["merge-base", base, "HEAD"])
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip()
    return base


def collect_changes(slot: str, range_base: str) -> dict[str, dict]:
    """Committed base..HEAD plus staged, unstaged and untracked files."""
    statuses: dict[str, set[str]] = {}
    for args in (
        ["diff", "--no-renames", "--name-status", "-z", range_base, "HEAD"],
        ["diff", "--no-renames", "--name-status", "-z", "--cached"],
        ["diff", "--no-renames", "--name-status", "-z"],
    ):
        result = run_git(slot, args)
        _absorb_name_status(result.stdout, statuses)
    untracked = run_git(slot, ["ls-files", "--others", "--exclude-standard", "-z"])
    for path in untracked.stdout.split("\0"):
        if path:
            statuses.setdefault(path, set()).add("?")

    files: dict[str, dict] = {}
    for path, codes in statuses.items():
        if path == "BRIEF.md":
            continue
        if "D" in codes:
            status = "D"
        elif "A" in codes:
            status = "A"
        elif "M" in codes:
            status = "M"
        else:
            status = "?"
        files[path] = {"path": path, "status": status, "added": 0, "deleted": 0}

    for args in (
        [range_base, "HEAD"],
        ["--cached"],
        [],
    ):
        for added, deleted, path in _numstat(slot, args):
            if path in files:
                files[path]["added"] += added
                files[path]["deleted"] += deleted

    for path, info in files.items():
        if info["status"] != "?":
            continue
        try:
            text = open(os.path.join(slot, path), encoding="utf-8", errors="replace").read()
        except OSError:
            text = ""
        info["added"] = len(text.splitlines())
    return files


def _absorb_name_status(stdout: str, statuses: dict[str, set[str]]) -> None:
    tokens = stdout.split("\0")
    i = 0
    while i + 1 < len(tokens):
        status = tokens[i]
        if not status:
            i += 1
            continue
        statuses.setdefault(tokens[i + 1], set()).add(status[:1])
        i += 2


# --------------------------------------------------------------------------
# context


class Context:
    def __init__(self, slot, base, range_base, brief, owned, protected, goldens, files, cfg, full):
        self.slot = slot
        self.base = base
        self.range_base = range_base
        self.brief = brief
        self.owned = owned
        self.protected = protected
        self.goldens = goldens
        self.files = files
        self.cfg = cfg
        self.full = full
        self._added: dict[str, list[str]] = {}
        self._base_text: dict[str, str | None] = {}
        self._new_text: dict[str, str | None] = {}

    def added_lines(self, path: str) -> list[str]:
        if path in self._added:
            return self._added[path]
        lines: list[str] = []
        for where in ([self.range_base, "HEAD"], ["--cached"], []):
            result = run_git(
                self.slot, ["diff", "--no-renames", "-U0", *where, "--", path]
            )
            for line in result.stdout.splitlines():
                if line.startswith("+") and not line.startswith("+++"):
                    lines.append(line[1:])
        if self.files.get(path, {}).get("status") == "?":
            try:
                text = open(
                    os.path.join(self.slot, path), encoding="utf-8", errors="replace"
                ).read()
            except OSError:
                text = ""
            lines.extend(text.splitlines())
        self._added[path] = lines
        return lines

    def base_text(self, path: str) -> str | None:
        if path not in self._base_text:
            result = run_git(self.slot, ["show", f"{self.range_base}:{path}"])
            self._base_text[path] = (
                result.stdout if result.returncode == 0 else None
            )
        return self._base_text[path]

    def new_text(self, path: str) -> str | None:
        if path not in self._new_text:
            full = os.path.join(self.slot, path)
            try:
                self._new_text[path] = open(
                    full, encoding="utf-8", errors="replace"
                ).read()
            except OSError:
                self._new_text[path] = None
        return self._new_text[path]

    def existing(self) -> list[str]:
        """Changed files that are still there (not deleted), sorted."""
        return sorted(
            p for p, info in self.files.items()
            if info["status"] != "D" and os.path.isfile(os.path.join(self.slot, p))
        )


def _result(status: str, detail: str = "", output: list[str] | None = None) -> dict:
    return {"status": status, "detail": detail, "output": output or []}


def _ok(detail: str = "") -> dict:
    return _result("ok", detail)


def _fail(detail: str, output: list[str] | None = None) -> dict:
    return _result("failed", detail, output)


def _capped(lines: list[str]) -> list[str]:
    if len(lines) <= DETAIL_CAP:
        return lines
    return lines[:DETAIL_CAP] + [f"… and {len(lines) - DETAIL_CAP} more"]


# --------------------------------------------------------------------------
# running a gate command


def split_command(text: str) -> list[str]:
    try:
        return wc.split_command(text)
    except ValueError as error:
        raise UsageError(str(error)) from error


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True
        )
    else:
        import signal

        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass


def run_command(args: list[str], cwd: str, timeout: int, env: dict) -> tuple[int | None, list[str], float]:
    """(exit code or None on timeout, output lines, seconds). Cannot start: InfraError."""
    exe = shutil.which(args[0]) or args[0]
    flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {
        "start_new_session": True
    }
    start = time.monotonic()
    try:
        proc = subprocess.Popen(
            [exe, *args[1:]], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", **flags,
        )
    except OSError as error:
        raise InfraError(f"cannot start command {' '.join(args)}: {error}") from error
    code: int | None
    try:
        out, _ = proc.communicate(timeout=timeout)
        code = proc.returncode
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:
            out, _ = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            out = ""
        code = None
    return code, (out or "").splitlines(), time.monotonic() - start


# --------------------------------------------------------------------------
# checks


def check_scope(ctx: Context) -> dict:
    offenders = [
        path for path in sorted(ctx.files) if not wc.any_glob(ctx.owned, path)
    ]
    if offenders:
        return _fail(
            f"{len(offenders)} changed file(s) outside the brief's owns list",
            [f"unowned: {path}" for path in offenders],
        )
    return _ok()


_SLOT_NUMBER = re.compile(r"slot-(\d+)\Z")


def is_doc_only(ctx: Context) -> bool:
    """A docs slot (``[slots] docs``) or a brief whose ``Route:`` says doc-only."""
    found = _SLOT_NUMBER.search(slot_name(ctx.slot))
    if found and int(found.group(1)) in ctx.cfg.slots.docs:
        return True
    for line in ctx.brief.splitlines():
        stripped = line.strip().lower()
        if stripped.startswith("route:") and "doc-only" in stripped:
            return True
    return False


def plan_gate(ctx: Context, gate: wc.Gate, units: list[str]) -> tuple[list[tuple[str, list[str]]], str]:
    """The runs of one gate as (label, argv), or ([], why it does not run)."""
    existing = ctx.existing()
    matching = [p for p in existing if gate.when is None or wc.any_glob(gate.when, p)]
    if gate.when is not None and not matching:
        return [], "no matching file"
    tokens = split_command(gate.run)
    if not tokens:
        raise UsageError(f"gate {gate.name!r}: empty command")
    for token in tokens:
        if "{files}" in token and token != "{files}":
            raise UsageError(f"gate {gate.name!r}: {{files}} must be a whole argument")
    per_file = any("{file}" in t for t in tokens)
    per_unit = any("{unit}" in t for t in tokens)
    wants_files = "{files}" in tokens
    if (per_file or wants_files) and not matching:
        return [], "no changed file"
    if per_unit and not units:
        return [], "no unit owned"
    variants: list[dict[str, str]] = [{}]
    if per_file:
        variants = [{**v, "file": f} for v in variants for f in matching]
    if per_unit:
        variants = [{**v, "unit": u} for v in variants for u in units]
    runs: list[tuple[str, list[str]]] = []
    for variant in variants:
        argv: list[str] = []
        for token in tokens:
            if token == "{files}":
                argv.extend(matching)
                continue
            token = token.replace("{python}", sys.executable).replace("{scripts}", SCRIPTS_DIR)
            for key, value in variant.items():
                token = token.replace("{" + key + "}", value)
            argv.append(token)
        label = gate.name + "".join(f"[{v}]" for v in variant.values())
        runs.append((label, argv))
    return runs, ""


def check_free_space(ctx: Context) -> None:
    need = ctx.cfg.checks.min_free_gb
    if need <= 0:
        return
    free = shutil.disk_usage(ctx.slot).free / 1024**3
    if free < need:
        raise InfraError(
            f"disk-full: {free:.1f} GB free where {ctx.slot} is, "
            f"[checks] min_free_gb is {need}; a full disk looks like a compile failure, "
            f"so the gates were not run"
        )


def check_gates(ctx: Context) -> dict:
    cfg = ctx.cfg
    if not cfg.gates:
        return _ok("no gates configured")
    doc_only = is_doc_only(ctx)
    units = owned_units(ctx.owned, ctx.slot, cfg.units)
    planned: list[tuple[wc.Gate, list[tuple[str, list[str]]], str]] = []
    for gate in cfg.gates:
        if doc_only and not gate.docs:
            planned.append((gate, [], "doc-only slot"))
            continue
        runs, why = plan_gate(ctx, gate, units)
        planned.append((gate, runs, why))
    if any(runs for _, runs, _ in planned):
        check_free_space(ctx)
    env = {**os.environ, "AW_BASE": ctx.range_base}
    parts: list[str] = []
    failures: list[str] = []
    output: list[list[str]] = []
    ran = 0
    for gate, runs, why in planned:
        if not runs:
            parts.append(f"{gate.name} skipped ({why})")
            continue
        for label, argv in runs:
            ran += 1
            code, lines, seconds = run_command(argv, ctx.slot, gate.timeout, env)
            if code == 0:
                parts.append(f"{label} ok {seconds:.1f}s")
                continue
            if code is None:
                what = f"timed out after {gate.timeout}s"
                lines = [*lines, f"(killed after the {gate.timeout}s timeout)"]
            else:
                what = f"exit {code}"
            parts.append(f"{label} FAILED {what} {seconds:.1f}s")
            failures.append(label)
            output.append([f"[{label}] {what}", *lines])
    if failures:
        if len(output) > 1 and not ctx.full:
            per = max(3, 12 // len(output))
            output = [block[:per] for block in output]
        flat = [line for block in output for line in block] if len(output) > 1 else output[0][1:]
        return _fail("; ".join(parts), flat)
    if ran == 0:
        return _ok("no gate applies to this change: " + "; ".join(parts))
    return _ok("; ".join(parts))


def check_doc_only(ctx: Context) -> dict:
    """A docs slot must not change what a code gate (``docs = false``, with ``when``) covers."""
    if not is_doc_only(ctx):
        return _ok()
    code_whens = [g for g in ctx.cfg.gates if not g.docs and g.when]
    offenders = [
        path
        for path in sorted(ctx.files)
        if any(wc.any_glob(g.when, path) for g in code_whens)
    ]
    if offenders:
        return _fail(
            f"{len(offenders)} code file(s) changed in a doc-only slot",
            [f"code: {path}" for path in offenders],
        )
    return _ok()


def check_protected(ctx: Context) -> dict:
    prot = ctx.cfg.protected
    offenders = []
    for path in sorted(ctx.files):
        hit = (
            path.lower() == wc.CONFIG_NAME
            or wc.any_glob(prot.files, path)
            or any(path == d or path.startswith(d + "/") for d in prot.dirs)
        )
        if hit and not wc.any_glob(ctx.protected, path):
            offenders.append(path)
    if offenders:
        return _fail(
            "protected file(s) changed without a protected: grant",
            [f"protected: {path}" for path in offenders],
        )
    return _ok()


def check_goldens(ctx: Context) -> dict:
    offenders = [
        path
        for path in sorted(ctx.files)
        if wc.any_glob(ctx.cfg.protected.goldens, path) and not wc.any_glob(ctx.goldens, path)
    ]
    if offenders:
        return _fail(
            "golden or replay file(s) changed without a goldens: grant",
            [f"golden: {path}" for path in offenders],
        )
    return _ok()


def _count(pattern, text: str) -> int:
    if pattern is None:
        return 0
    return len(re.compile(pattern.pattern, pattern.flags | re.MULTILINE).findall(text))


def check_weakening(ctx: Context) -> dict:
    tests = ctx.cfg.tests
    if not tests.files:
        return _ok("no [tests] configured")
    offenders: list[str] = []
    for path in sorted(ctx.files):
        info = ctx.files[path]
        if info["status"] not in ("M", "D") or not wc.any_glob(tests.files, path):
            continue
        base = ctx.base_text(path)
        if base is None:
            continue
        new = ctx.new_text(path)
        if info["status"] == "D" or new is None:
            offenders.append(f"{path}: deleted")
            continue
        before = [_count(tests.case, base), _count(tests.assert_, base), _count(tests.skip, base)]
        after = [_count(tests.case, new), _count(tests.assert_, new), _count(tests.skip, new)]
        if after[0] < before[0] or after[1] < before[1] or after[2] > before[2]:
            offenders.append(
                f"{path}: cases {before[0]}->{after[0]}, "
                f"asserts {before[1]}->{after[1]}, skips {before[2]}->{after[2]}"
            )
    if offenders:
        return _fail(f"{len(offenders)} test file(s) weakened", offenders)
    return _ok()


def check_forbid(ctx: Context) -> dict:
    if not ctx.cfg.forbids:
        return _ok("no [[forbid]] configured")
    offenders: list[str] = []
    for rule in ctx.cfg.forbids:
        for path in sorted(ctx.files):
            if ctx.files[path]["status"] == "D":
                continue
            if not wc.any_glob(rule.files, path) or wc.any_glob(rule.except_, path):
                continue
            for line in ctx.added_lines(path):
                if rule.pattern.search(line):
                    offenders.append(f"{rule.name}: {path}: {line.strip()}")
    if offenders:
        names = sorted({o.split(":", 1)[0] for o in offenders})
        return _fail(
            f"{len(offenders)} new line(s) match a forbidden pattern ({', '.join(names)})",
            _capped(offenders),
        )
    return _ok()


# --------------------------------------------------------------------------
# docsig (opt-in, [checks] docsig = true): a doc change must carry a signed
# agent-log entry, prior entries must survive, and edits must leave no debris.


# A0-15 (lesson L8): a doc trim must not delete, edit or reorder a dated
# agent-log entry, corrupt its `·` separator, or leave heredoc debris.
_AGENT_LOG_HEADING = re.compile(r"^##\s+Agent log\s*$")
_AGENT_LOG_ENTRY = re.compile(r"^- \d{4}-\d{2}-\d{2}\b")
_AGENT_LOG_SIGNATURE = re.compile(r"^- \d{4}-\d{2}-\d{2} \(UTC\) · ")
_HEREDOC_REMNANTS = frozenset({"EOF", "PY", "MD", "END", '"', "'", '"""', "'''"})
DETAIL_CAP = 20


def agent_log_entries(text: str) -> list[tuple[int, str]]:
    """The (1-based line number, line) of dated entries in `## Agent log`.

    The section ends at the next level-1 or level-2 heading, so an entry
    elsewhere in the file is not an agent-log line.
    """
    entries: list[tuple[int, str]] = []
    inside = False
    for number, line in enumerate(text.splitlines(), 1):
        if _AGENT_LOG_HEADING.match(line):
            inside = True
            continue
        if inside and re.match(r"^#{1,2} ", line):
            inside = False
            continue
        if inside and _AGENT_LOG_ENTRY.match(line):
            entries.append((number, line))
    return entries


def _last_nonblank(text: str | None) -> str | None:
    """The final line holding any non-whitespace, stripped, if there is one."""
    if text is None:
        return None
    for line in reversed(text.splitlines()):
        if line.strip():
            return line.strip()
    return None


def _bad_separator(line: str) -> bool:
    """Whether a new dated entry's field separators are not ` · ` (U+00B7).

    A field separator is the middot with one space on each side: anything
    else (`Â·`, a replacement character, a plain `.`/`-`/`?` after the date)
    means the line was mangled. The signature separator after `(UTC)` is
    always required; any other middot must be spaced the same way.
    """
    if _AGENT_LOG_SIGNATURE.match(line) is None:
        return True
    if "\ufffd" in line:
        return True
    for found in re.finditer("·", line):
        before = line[found.start() - 1] if found.start() else ""
        after = line[found.end()] if found.end() < len(line) else ""
        if before != " " or after != " ":
            return True
    return False


def agent_log_problems(path: str, base: str | None, new: str) -> list[str]:
    """A0-15 details for one changed `.md`: prior entries kept, no debris."""
    problems: list[str] = []
    base_entries = agent_log_entries(base or "")
    new_entries = agent_log_entries(new)
    new_lines = [line for _, line in new_entries]
    positions: list[int] = []
    for _, line in base_entries:
        try:
            positions.append(new_lines.index(line))
        except ValueError:
            problems.append(f'{path}: deleted agent-log line "{line[:60]}"')
    if any(later <= earlier for earlier, later in zip(positions, positions[1:])):
        problems.append(f"{path}: agent-log line moved")

    base_lines = {line for _, line in base_entries}
    for number, line in new_entries:
        if line not in base_lines and _bad_separator(line):
            problems.append(f"{path}:{number} bad separator")

    last_new = _last_nonblank(new)
    if last_new in _HEREDOC_REMNANTS and last_new != _last_nonblank(base):
        problems.append(f'{path}: trailing heredoc remnant "{last_new}"')
    return problems


def check_docsig(ctx: Context) -> dict:
    if not ctx.cfg.checks.docsig:
        return _ok("off: [checks] docsig = false")
    today = os.environ.get("AW_TODAY") or datetime.datetime.now(
        datetime.timezone.utc
    ).strftime("%Y-%m-%d")
    # An entry written when the work began is still right after a UTC
    # midnight: accept dates from the oldest commit in base..HEAD to today.
    # With no commits in the range, only today.
    first = today
    stamps = run_git(ctx.slot, ["log", "--format=%ct", f"{ctx.range_base}..HEAD"])
    commit_days = [
        datetime.datetime.fromtimestamp(int(s), datetime.timezone.utc).strftime("%Y-%m-%d")
        for s in stamps.stdout.split()
        if s.isdigit()
    ]
    if stamps.returncode == 0 and commit_days:
        first = min(min(commit_days), today)
    wanted = today if first == today else f"{first}..{today}"
    signature = re.compile(r"^- (\d{4}-\d{2}-\d{2}) \(UTC\) · ")

    def signed(line: str) -> bool:
        found = signature.match(line)
        return bool(found) and first <= found.group(1) <= today

    offenders: list[str] = []
    for path in sorted(ctx.files):
        if not path.endswith(".md") or ctx.files[path]["status"] == "D":
            continue
        if path in ("BRIEF.md",) or path.startswith(".claude/agents/"):
            continue
        if path.startswith(".opencode/agents/") or "fixtures" in path.split("/"):
            continue
        if not any(signed(line) for line in ctx.added_lines(path)):
            offenders.append(f"{path}: no added agent-log entry dated {wanted} (UTC)")
        new = ctx.new_text(path)
        if new is not None:
            offenders.extend(agent_log_problems(path, ctx.base_text(path), new))
    if offenders:
        shown = _capped(offenders)
        return _fail(
            f"{len(offenders)} docsig problem(s); new entries dated {wanted} (UTC)",
            shown,
        )
    return _ok()


CHECK_FUNCTIONS = {
    "scope": check_scope,
    "gates": check_gates,
    "doc-only": check_doc_only,
    "protected": check_protected,
    "goldens": check_goldens,
    "weakening": check_weakening,
    "forbid": check_forbid,
    "docsig": check_docsig,
}


# --------------------------------------------------------------------------
# driver


def parse_skip(values: list[str]) -> set[str]:
    names: set[str] = set()
    for value in values:
        for name in value.split(","):
            name = name.strip()
            if not name:
                continue
            if name not in CHECKS:
                raise UsageError(f"unknown --skip name: {name}")
            names.add(name)
    return names


def load_config(slot: str) -> wc.Config:
    """The settings of the PROJECT, never the slot's own copy: ``$AW_REPO``,
    else the main worktree of the slot."""
    try:
        if os.environ.get(wc.ENV_REPO):
            return wc.load()
        result = run_git(slot, ["rev-parse", "--path-format=absolute", "--git-common-dir"])
        common = result.stdout.strip()
        if result.returncode != 0 or not common:
            raise UsageError("cannot find the project root: git rev-parse --git-common-dir failed")
        if os.path.basename(common.rstrip("/\\")) != ".git":
            raise UsageError(
                f"cannot find the project root from {common} (a bare repository?); set ${wc.ENV_REPO}"
            )
        return wc.load(os.path.dirname(common.rstrip("/\\")))
    except wc.ConfigError as error:
        raise UsageError(f"settings: {error}") from error


_BRIEF_HEADER = re.compile(r"^# (?:Review b|B)rief — (\S+) ·")


def default_brief_path(slot: str, task: str, cfg: wc.Config) -> str:
    """The brief to use without --brief: the slot's, unless it is another task's.

    A slot is reused, so its BRIEF.md may be for a different task than the
    one being verified. Only a first line naming a *different* task ID sends
    us to ``<runs>/briefs/<ID>.md`` in the project root; a header with no ID,
    or this ID, keeps the slot's brief.
    """
    slot_brief = os.path.join(slot, "BRIEF.md")
    try:
        with open(slot_brief, encoding="utf-8", errors="replace") as handle:
            first = handle.readline()
    except OSError:
        return slot_brief
    match = _BRIEF_HEADER.match(first)
    if not match or match.group(1) == task:
        return slot_brief
    filed = str(cfg.root / cfg.paths.runs / "briefs" / f"{task}.md")
    if os.path.isfile(filed):
        return filed
    raise UsageError(
        f"no-brief: {slot_brief} is the brief for {match.group(1)}, "
        f"and {filed} does not exist for {task}"
    )


def evaluate(args: argparse.Namespace) -> tuple[str, str | None, list[dict], dict[str, dict]]:
    skip = parse_skip(args.skip)
    slot = os.path.abspath(args.slot)
    if not os.path.isdir(slot):
        raise UsageError(f"slot is not a directory: {args.slot}")
    if not is_worktree(slot):
        raise UsageError(f"slot is not a git worktree: {args.slot}")
    cfg = load_config(slot)

    brief_path = args.brief or default_brief_path(slot, args.task, cfg)
    if not os.path.isfile(brief_path):
        raise UsageError(f"brief not found: {brief_path}")
    try:
        brief_text = open(brief_path, encoding="utf-8", errors="replace").read()
    except OSError as error:
        raise UsageError(f"cannot read brief: {error}") from error
    owned, protected, goldens = parse_brief(brief_text)
    if not owned:
        raise UsageError(f"brief has no '## Files you own' bullets: {brief_path}")

    base = resolve_base(slot, args.base, cfg.main_branch)
    range_base = commit_range_base(slot, base)
    files = collect_changes(slot, range_base)
    ctx = Context(slot, base, range_base, brief_text, owned, protected, goldens, files, cfg, args.full)

    checks: list[dict] = []
    for name in CHECKS:
        if name in skip:
            checks.append({"name": name, **_result("skipped")})
            continue
        result = CHECK_FUNCTIONS[name](ctx)
        checks.append({"name": name, **result})
    verdict = "FAIL" if any(c["status"] == "failed" for c in checks) else "PASS"
    return verdict, None, checks, files


def slot_name(slot: str) -> str:
    absolute = os.path.abspath(slot)
    return os.path.basename(absolute.rstrip("\\/")) or absolute


def render_json(
    task: str, verdict: str, error: str | None, checks: list[dict], files: dict
) -> str:
    document = {
        "tool": "verify_task",
        "version": 1,
        "task": task,
        "verdict": verdict,
        "error": error,
        "checks": [
            {
                "name": c["name"],
                "status": c["status"],
                "detail": c.get("detail", ""),
                "output": list(c.get("output", [])),
            }
            for c in checks
        ],
        "files": [
            {
                "path": info["path"],
                "added": info["added"],
                "deleted": info["deleted"],
                "status": info["status"],
            }
            for info in sorted(files.values(), key=lambda item: item["path"])
        ],
    }
    return json.dumps(document)


def render_text(
    task: str,
    verdict: str,
    error: str | None,
    checks: list[dict],
    name: str,
    elapsed: float,
    full: bool,
) -> str:
    failed = sum(1 for c in checks if c["status"] == "failed")
    lines = [f"{verdict} {task} verify · {name} · {failed}/{TOTAL} failed · {elapsed:.1f}s"]
    if error:
        lines.append(f"error: {error}")
    for check in checks:
        if check["status"] == "ok":
            detail = check.get("detail") or ""
            lines.append(
                f"{check['name']}: ok ({detail})" if detail else f"{check['name']}: ok"
            )
        elif check["status"] == "skipped":
            lines.append(f"{check['name']}: skipped")
        else:
            lines.append(f"{check['name']}: FAILED ({check.get('detail', '')})")
    for check in checks:
        if check["status"] != "failed" or not check.get("output"):
            continue
        lines.append(f"--- {check['name']} ---")
        output = check["output"]
        if not full:
            output = output[:12]
        lines.extend(output)
    if not full and len(lines) > 40:
        lines = lines[:40]
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="verify_task.py",
        description="Verify a worker's slot against its brief; exit 0 pass, 1 fail, 2 error.",
    )
    parser.add_argument("task", metavar="ID", help="the task ID being verified")
    parser.add_argument("--slot", required=True, help="the worktree to inspect")
    parser.add_argument("--brief", help="brief path; default <slot>/BRIEF.md")
    parser.add_argument("--base", help="changed-set base ref")
    parser.add_argument(
        "--skip",
        action="append",
        default=[],
        metavar="NAME[,NAME...]",
        help="checks to report as skipped",
    )
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    parser.add_argument("--full", action="store_true", help="lift the output caps")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    start = time.monotonic()
    args = build_parser().parse_args(argv)
    name = slot_name(args.slot)
    if args.json:
        try:
            verdict, _, checks, files = evaluate(args)
        except UsageError as error:
            print(render_json(args.task, "ERROR", str(error), [], {}))
            return 2
        except InfraError as error:
            print(render_json(args.task, "ERROR", str(error), [], {}))
            return 2
        print(render_json(args.task, verdict, None, checks, files))
        return 0 if verdict == "PASS" else 1

    checks: list[dict] = []
    files: dict[str, dict] = {}
    try:
        verdict, _, checks, files = evaluate(args)
    except UsageError as error:
        sys.stdout.write(
            render_text(args.task, "ERROR", str(error), checks, name, time.monotonic() - start, args.full)
        )
        return 2
    except InfraError as error:
        sys.stdout.write(
            render_text(args.task, "ERROR", str(error), checks, name, time.monotonic() - start, args.full)
        )
        return 2
    sys.stdout.write(
        render_text(args.task, verdict, None, checks, name, time.monotonic() - start, args.full)
    )
    return 0 if verdict == "PASS" else 1



if __name__ == "__main__":
    sys.exit(main())
