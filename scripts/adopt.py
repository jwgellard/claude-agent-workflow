#!/usr/bin/env python3
"""Put the agent workflow into a project: settings, OpenCode agents, starter documents, slots.

    python adopt.py [--root DIR] [--kind KIND] [--name NAME] [--main-branch B]
                    [--no-slots] [--write]

Without ``--write`` it is a dry run: it prints every file it would write and
every slot it would create, and writes nothing. With ``--write`` it does them.
It never overwrites a file (an existing file is reported as kept), appends to
``.gitignore`` only lines that are missing, and never commits. It refuses a
folder that is not the top of a git repository, because slots are git
worktrees. Running it twice changes nothing the second time.

What it writes, all relative to the project root:

* ``agent-workflow.toml`` - from ``examples/<KIND>.toml`` when ``--kind`` is
  given, else a starter with no gates (the project's name is ``--name``, else
  its folder name).
* ``opencode.json`` and ``.opencode/agents/<name>-<role>.md`` for the roles
  implement, tests, review, scout and grunt, from ``templates/opencode``. The
  project's gate commands become the shell commands the read-only roles may run.
* The state, backlog and lessons files at the configured ``[paths]``.
* ``.gitignore`` lines for the runs folder and ``BRIEF.md``.
* One ``git worktree add --detach`` per slot in ``[slots] build`` and ``docs``.

Standard library only, Python 3.11+. Exit 0 on success (also for a dry run),
2 when it refuses or the settings are wrong.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

import workflow_config

PLUGIN = Path(__file__).resolve().parent.parent
TEMPLATES = PLUGIN / "templates"
EXAMPLES = PLUGIN / "examples"
ROLES = ("implement", "tests", "review", "scout", "grunt")

# Commands that add or change a project's dependencies. Every worker that may
# run any shell command is denied these: a new dependency is the user's call.
DEPENDENCY_COMMANDS = (
    "pip install", "pip3 install", "python -m pip install",
    "npm install", "npm i ", "yarn add", "pnpm add",
    "go get", "gem install", "composer require", "dotnet add",
    "cargo add", "cargo update", "cargo install",
)

STARTER = """\
# Settings for the agent workflow. All paths are relative to this file's folder.
# Keys not listed here take their defaults; an unknown key is an error.
[project]
name = "{name}"
main_branch = "{branch}"

[slots]                   # worktrees that workers build in
dir = "../{name}-slots"
build = [1]               # slots that may run a heavy build
docs = [2]                # slots that never do (documents, reviews)
max_builds = 1            # heavy builds at once on this machine
# generated = ["build/"]  # untracked output folders: they never occupy a slot

[paths]
state = "docs/PROJECT_STATE.md"
backlog = "tasks/BACKLOG.md"
tasks = "tasks"
lessons = "docs/LESSONS.md"
runs = ".agents"

# Files only the owner may change; edits are blocked unless a brief grants them.
# [protected]
# files = ["path/to/file"]
# dirs = ["path/to/folder"]
# goldens = ["**/goldens/**"]

# Formatter run after each edit by the plugin's hook.
# [[format]]
# files = ["**/*.py"]
# run = "black {{file}}"

# What the verifier runs on a worker's result, in order. {{unit}} and {{files}} are filled in.
# [[gate]]
# name = "test"
# run = "python -m unittest"
# timeout = 600
"""


class Refused(Exception):
    """Adopt cannot go on; the message says why and what to do."""


@dataclass
class Action:
    verb: str  # write | keep | append | slot | skip
    what: str
    detail: str = ""
    path: Path | None = None
    content: str = ""


# -- git ---------------------------------------------------------------------


def git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True, errors="replace"
        )
    except FileNotFoundError as error:
        raise Refused("git is not installed or not on PATH; slots are git worktrees") from error


def check_repo(root: Path) -> None:
    if not root.is_dir():
        raise Refused(f"{root} is not a folder")
    proc = git(root, "rev-parse", "--show-toplevel")
    if proc.returncode != 0:
        raise Refused(
            f"{root} is not a git repository, and slots are git worktrees. "
            f"Run `git init` there, make a first commit, then run adopt again."
        )
    top = Path(proc.stdout.strip()).resolve()
    if top != root:
        raise Refused(
            f"{root} is inside the git repository at {top}. "
            f"Run adopt from its top folder, or pass --root {top}."
        )


def has_commit(root: Path) -> bool:
    return git(root, "rev-parse", "--verify", "-q", "HEAD").returncode == 0


def current_branch(root: Path) -> str:
    proc = git(root, "symbolic-ref", "--short", "-q", "HEAD")
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else "main"


# -- the settings file -------------------------------------------------------


def default_name(root: Path) -> str:
    name = re.sub(r"[^A-Za-z0-9_.-]+", "-", root.name).strip("-._").lower()
    return name or "project"


def settings_text(kind: str | None, name: str, branch: str) -> str:
    if kind is None:
        return STARTER.format(name=name, branch=branch)
    source = EXAMPLES / f"{kind}.toml"
    if not source.is_file():
        known = ", ".join(sorted(p.stem for p in EXAMPLES.glob("*.toml"))) or "none"
        raise Refused(f"no example settings file for kind {kind!r} (known: {known})")
    text = source.read_text(encoding="utf-8")
    old = tomllib.loads(text).get("project", {}).get("name", "")
    head, marker, tail = text.partition("[project]")
    tail = re.sub(r'(?m)^name\s*=\s*"[^"]*"', f'name = "{name}"', tail, count=1)
    tail = re.sub(r'(?m)^main_branch\s*=\s*"[^"]*"', f'main_branch = "{branch}"', tail, count=1)
    text = head + marker + tail
    if old:
        text = text.replace(f"../{old}-slots", f"../{name}-slots")
    return text


def load_settings(root: Path, kind: str | None, name: str, branch: str) -> tuple[workflow_config.Config, str | None]:
    """The checked settings, and the text to write when the file does not exist yet."""
    file = root / workflow_config.CONFIG_NAME
    try:
        if file.is_file():
            return workflow_config.load_file(file), None
        text = settings_text(kind, name, branch)
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError as error:
            raise workflow_config.ConfigError(f"{file}: not valid TOML: {error}") from error
        return workflow_config.parse(data, file, root), text
    except workflow_config.ConfigError as error:
        raise Refused(str(error)) from error


# -- OpenCode agents ---------------------------------------------------------


def gate_prefixes(cfg: workflow_config.Config) -> list[str]:
    """Each gate command as an OpenCode shell pattern: ``{unit}`` and ``{files}`` become ``*``,
    ``{python}`` the plain command a worker types."""
    out: list[str] = []
    for gate in cfg.gates:
        if "{scripts}" in gate.run:
            continue  # a path of this machine, outside the project: only the verifier runs it
        pattern = re.sub(r"\{(?:unit|files|file)\}", "*", gate.run.strip())
        pattern = pattern.replace("{python}", "python")
        if pattern not in out:
            out.append(pattern)
    return out


def test_edit_globs(cfg: workflow_config.Config) -> list[str]:
    patterns = list(cfg.tests.files) or ["tests/**", "test/**"]
    out: list[str] = []
    for pattern in patterns:
        pattern = pattern.replace("\\", "/")
        for variant in (pattern, pattern[3:] if pattern.startswith("**/") else None):
            if variant and variant not in out:
                out.append(variant)
    return out


def doc_edit_globs(cfg: workflow_config.Config) -> list[str]:
    out = ["docs/**", f"{cfg.paths.tasks}/**", f"{cfg.paths.adr}/**"]
    for path in (cfg.paths.state, cfg.paths.backlog, cfg.paths.lessons):
        out.append(path)
    return list(dict.fromkeys(out))


def rule_lines(patterns: list[str], verdict: str) -> list[str]:
    return [f"{json.dumps(pattern)}: {verdict}" for pattern in patterns]


def render_template(text: str, cfg: workflow_config.Config) -> str:
    """Fill ``{name}`` and the whole-line placeholders of one OpenCode template."""
    lines_for = {
        "{gate_allows}": rule_lines(gate_prefixes(cfg), "allow"),
        "{test_edit_rules}": rule_lines(test_edit_globs(cfg), "allow"),
        "{doc_edit_rules}": rule_lines(doc_edit_globs(cfg), "allow"),
        "{dependency_denies}": rule_lines([f"{c}*" for c in DEPENDENCY_COMMANDS], "deny"),
    }
    out: list[str] = []
    for line in text.splitlines():
        token = line.strip()
        if token in lines_for:
            indent = line[: len(line) - len(line.lstrip())]
            out.extend(indent + rule for rule in lines_for[token])
        else:
            out.append(line)
    return "\n".join(out).replace("{name}", cfg.name) + "\n"


def agent_files(cfg: workflow_config.Config) -> list[tuple[str, str]]:
    """(relative path, content) of ``opencode.json`` and the five agent files."""
    files = [("opencode.json", (TEMPLATES / "opencode" / "opencode.json").read_text(encoding="utf-8"))]
    for role in ROLES:
        template = (TEMPLATES / "opencode" / "agents" / f"{role}.md").read_text(encoding="utf-8")
        files.append((f".opencode/agents/{cfg.name}-{role}.md", render_template(template, cfg)))
    return files


# -- starter documents -------------------------------------------------------


def starter_docs(cfg: workflow_config.Config) -> list[tuple[str, str]]:
    today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    out = []
    for rel, template in (
        (cfg.paths.state, "PROJECT_STATE.md"),
        (cfg.paths.backlog, "BACKLOG.md"),
        (cfg.paths.lessons, "LESSONS.md"),
    ):
        text = (TEMPLATES / "docs" / template).read_text(encoding="utf-8")
        out.append((rel, text.replace("{name}", cfg.name).replace("{date}", today)))
    return out


# -- planning and doing ------------------------------------------------------


def plan_file(root: Path, rel: str, content: str) -> Action:
    path = root / rel
    if path.exists():
        return Action("keep", rel, "exists", path)
    return Action("write", rel, "", path, content)


def plan_gitignore(root: Path, cfg: workflow_config.Config) -> Action | None:
    path = root / ".gitignore"
    runs = cfg.paths.runs.strip("/")
    wanted = [(f"/{runs}/", {f"/{runs}/", f"{runs}/", f"/{runs}", runs}), ("/BRIEF.md", {"/BRIEF.md", "BRIEF.md"})]
    have = set()
    if path.is_file():
        have = {line.strip() for line in path.read_text(encoding="utf-8", errors="replace").splitlines()}
    missing = [line for line, accepted in wanted if not (accepted & have)]
    if not missing:
        return Action("keep", ".gitignore", "already ignores the runs folder and BRIEF.md", path)
    verb = "append" if path.is_file() else "write"
    return Action(verb, ".gitignore", ", ".join(missing), path, "\n".join(missing) + "\n")


def plan_slots(root: Path, cfg: workflow_config.Config) -> list[Action]:
    actions = []
    commit = has_commit(root)
    for number in sorted(set(cfg.slots.build) | set(cfg.slots.docs)):
        path = cfg.slots.dir / f"slot-{number}"
        kind = "build" if number in cfg.slots.build else "docs"
        if path.exists():
            actions.append(Action("keep", str(path), f"slot {number} ({kind}) exists", path))
        elif not commit:
            actions.append(Action(
                "skip", str(path),
                f"slot {number} ({kind}): the repository has no commit yet; make one, then run adopt --write again",
                path,
            ))
        else:
            actions.append(Action("slot", str(path), f"slot {number} ({kind}): git worktree add --detach", path))
    return actions


def build_plan(root: Path, kind: str | None, name: str | None, branch: str | None, slots: bool) -> tuple[workflow_config.Config, list[Action]]:
    check_repo(root)
    cfg, text = load_settings(root, kind, name or default_name(root), branch or current_branch(root))
    if text is None:
        actions = [Action("keep", workflow_config.CONFIG_NAME, "exists", root / workflow_config.CONFIG_NAME)]
    else:
        actions = [plan_file(root, workflow_config.CONFIG_NAME, text)]
    for rel, content in agent_files(cfg):
        actions.append(plan_file(root, rel, content))
    for rel, content in starter_docs(cfg):
        actions.append(plan_file(root, rel, content))
    ignore = plan_gitignore(root, cfg)
    if ignore:
        actions.append(ignore)
    if slots:
        actions.extend(plan_slots(root, cfg))
    return cfg, actions


def perform(root: Path, action: Action) -> None:
    assert action.path is not None
    if action.verb == "write":
        action.path.parent.mkdir(parents=True, exist_ok=True)
        # "x" refuses to overwrite: a file that appeared since planning is kept.
        try:
            with open(action.path, "x", encoding="utf-8", newline="\n") as handle:
                handle.write(action.content)
        except FileExistsError:
            action.verb, action.detail = "keep", "exists"
    elif action.verb == "append":
        existing = action.path.read_text(encoding="utf-8", errors="replace")
        sep = "" if not existing or existing.endswith("\n") else "\n"
        with open(action.path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(sep + action.content)
    elif action.verb == "slot":
        action.path.parent.mkdir(parents=True, exist_ok=True)
        proc = git(root, "worktree", "add", "--detach", str(action.path))
        if proc.returncode != 0:
            raise Refused(f"git worktree add failed for {action.path}: {proc.stderr.strip()}")


def report(cfg: workflow_config.Config, actions: list[Action], write: bool, root: Path) -> list[str]:
    todo = [a for a in actions if a.verb in ("write", "append", "slot")]
    skipped = [a for a in actions if a.verb == "skip"]
    kept = [a for a in actions if a.verb == "keep"]
    if not todo:
        head = f"NOTHING TO DO {cfg.name}: {len(kept)} kept"
    elif write:
        head = f"ADOPTED {cfg.name}: {len(todo)} done, {len(kept)} kept"
    else:
        head = f"DRY RUN {cfg.name}: {len(todo)} to do, {len(kept)} kept; nothing was written (add --write)"
    lines = [head + (f", {len(skipped)} skipped" if skipped else "")]
    tense = {"write": "wrote" if write else "would write",
             "append": "appended to" if write else "would append to",
             "slot": "created" if write else "would create",
             "keep": "kept", "skip": "skipped"}
    for action in actions:
        detail = f"  ({action.detail})" if action.detail else ""
        lines.append(f"  {tense[action.verb]:<15} {action.what}{detail}")
    if write and todo:
        lines.append("next:")
        if not cfg.gates:
            lines.append(
                f"  - add [[gate]] tables (and [protected]) to {workflow_config.CONFIG_NAME}; "
                f"the review agents may only run those commands. Compare generated permissions in a scratch copy "
                f"and merge changes manually, preserving custom agent files."
            )
        lines.append("  - read the new files, then commit them; adopt never commits")
        lines.append(f"  - say \"start working\" in this project to begin as the manager")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Put the agent workflow into a project (dry run unless --write).")
    parser.add_argument("--root", default=".", help="the project's top folder (default: the current folder)")
    parser.add_argument("--kind", help="start from examples/<KIND>.toml instead of the bare starter")
    parser.add_argument("--name", help="project name (default: the folder name)")
    parser.add_argument("--main-branch", help="main branch (default: the current branch)")
    parser.add_argument("--no-slots", action="store_true", help="do not create the slot worktrees")
    parser.add_argument("--write", action="store_true", help="do it; without this nothing is written")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    try:
        cfg, actions = build_plan(root, args.kind, args.name, args.main_branch, not args.no_slots)
        if args.write:
            for action in actions:
                perform(root, action)
    except Refused as error:
        print(f"REFUSED: {error}", file=sys.stderr)
        return 2
    print("\n".join(report(cfg, actions, args.write, root)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
