#!/usr/bin/env python3
"""PreToolUse hook: block edits to protected files (A0-6, TEMPLATES §6).

Reads one Claude Code hook JSON object on stdin, finds the project of the
edited file (the nearest parent folder holding ``agent-workflow.toml``), and
matches the path relative to that root against the ``[protected]`` rules of
that file. Exit 0 allows, exit 2 blocks with the reason on stderr. A hook bug
must never block work: malformed input, a missing ``file_path`` or a path in
no project (no settings file above it) all exit 0, silently.
"""

from __future__ import annotations

import json
import os
import sys

import workflow_config

WINDOWS = os.name == "nt"


def norm(path: str) -> str:
    """Relative path with '/' separators, lowercased on Windows."""
    path = path.replace("\\", "/")
    return path.lower() if WINDOWS else path


def rule_for(cfg: workflow_config.Config, rel: str) -> str | None:
    """The protected rule of *cfg* matching *rel*, or None. First match wins.

    ``files`` and ``goldens`` are globs anchored at the project root (see
    ``workflow_config.glob_match``); ``dirs`` protect everything below them.
    """
    rel = rel.replace("\\", "/")
    for pattern in cfg.protected.files:
        if workflow_config.glob_match(pattern, rel):
            return pattern
    for directory in cfg.protected.dirs:
        if norm(rel) == norm(directory) or norm(rel).startswith(norm(directory) + "/"):
            return directory + "/**"
    for pattern in cfg.protected.goldens:
        if workflow_config.glob_match(pattern, rel):
            return pattern
    return None


def allowlisted(rel: str) -> bool:
    listed = os.environ.get("AW_ALLOW_PROTECTED", "")
    wanted = {norm(entry.strip()) for entry in listed.split(",") if entry.strip()}
    return norm(rel) in wanted


def main() -> int:
    try:
        data = json.loads(sys.stdin.read() or "{}")
        file_path = (data.get("tool_input") or {}).get("file_path")
        if not isinstance(file_path, str) or not file_path:
            raise ValueError("no file_path in hook input")
        absolute = os.path.realpath(file_path)
        # No settings file above the edited file: not a project of ours, allow.
        cfg = workflow_config.load_if_present(os.path.dirname(absolute))
        if cfg is None:
            return 0
        rel = os.path.relpath(absolute, cfg.root).replace(os.sep, "/")
        rule = rule_for(cfg, rel)
        if rule is None or allowlisted(rel):
            return 0
        sys.stderr.write(
            f"protect.py: {rel} is protected ({rule}); ask the user, "
            f"then re-run with AW_ALLOW_PROTECTED={rel}\n"
        )
        return 2
    except Exception as exc:  # noqa: BLE001 - a hook bug must not block work.
        sys.stderr.write(f"protect.py: hook error, allowing: {exc}\n")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
