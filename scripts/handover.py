#!/usr/bin/env python3
"""SessionStart hook: re-print the handover after a compaction (A0-6).

Reads one Claude Code hook JSON object on stdin, finds the project from its
``cwd`` (falling back to the process cwd: the nearest parent folder holding
``agent-workflow.toml``), and prints the ``## Handover`` block from the
project's state file (``[paths] state``) up to the next ``## `` heading,
prefixed by one line. A project with no settings file, a missing file or a
missing block prints nothing and exits 0.
"""

from __future__ import annotations

import json
import os
import sys

import workflow_config

HEADING = "## Handover"
PREFIX = "Handover from {state} (re-injected after compaction):"


def handover_block(text: str) -> list[str] | None:
    """The ``## Handover`` heading and its lines up to the next heading."""
    lines = text.splitlines()
    try:
        start = next(i for i, line in enumerate(lines) if line.strip() == HEADING)
    except StopIteration:
        return None
    block: list[str] = []
    for line in lines[start:]:
        if block and line.startswith("## "):
            break
        block.append(line)
    while block and not block[-1].strip():
        block.pop()
    return block


def main() -> int:
    # Any exception, not just OSError: a non-UTF-8 PROJECT_STATE.md must not
    # escape as a decode error and make the hook exit non-zero.
    try:
        cwd: object = None
        try:
            data = json.loads(sys.stdin.read() or "{}")
            if isinstance(data, dict):
                cwd = data.get("cwd")
        except Exception:  # noqa: BLE001 - fall back to the process cwd.
            cwd = None
        start = cwd if isinstance(cwd, str) and cwd else os.getcwd()
        cfg = workflow_config.load_if_present(start)
        if cfg is None:
            return 0
        path = str(cfg.path(cfg.paths.state))
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            return 0
        block = handover_block(text)
        if not block:
            return 0
        sys.stdout.write(PREFIX.format(state=cfg.paths.state) + "\n" + "\n".join(block) + "\n")
        return 0
    except Exception:  # noqa: BLE001 - a hook bug must not block work.
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
