#!/usr/bin/env python3
"""PostToolUse hook: format an edited file with the project's own command.

Reads one Claude Code hook JSON object on stdin. The project (the nearest
parent folder of the edited file holding ``agent-workflow.toml``) says how to
format by ``[[format]]`` tables, each with ``files`` (globs, relative to the
project root) and ``run`` (a command line in which ``{file}`` is the edited
file's path). Every table whose ``files`` match runs, in order, with the project
root as its folder. No settings file, no ``[[format]]`` table or no match: it
does nothing, silently.

Always exits 0; a missing program or a failing command prints one stderr line.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys

import workflow_config


def command_for(template: str, file_path: str) -> list[str]:
    """The argv of *template* with ``{file}`` filled in, one token at a time so a
    path with spaces needs no quoting."""
    return [token.replace("{file}", file_path) for token in shlex.split(template)]


def main() -> int:
    # Every exception is caught here, not just OSError: a formatter can emit
    # bytes that do not decode, and a hook trapped by a decode error would exit
    # non-zero and block the edit. "Always exit 0" means exit 0 no matter what.
    try:
        data = json.loads(sys.stdin.read() or "{}")
        file_path = (data.get("tool_input") or {}).get("file_path")
        if not isinstance(file_path, str) or not file_path:
            return 0
        file_path = os.path.realpath(file_path)
        if not os.path.isfile(file_path):
            return 0
        cfg = workflow_config.load_if_present(os.path.dirname(file_path))
        if cfg is None or not cfg.formats:
            return 0
        rel = os.path.relpath(file_path, cfg.root).replace(os.sep, "/")
        for fmt in cfg.formats:
            if workflow_config.any_glob(fmt.files, rel) is None:
                continue
            argv = command_for(fmt.run, file_path)
            if not argv:
                continue
            program = shutil.which(argv[0], path=None)
            if program is None:
                sys.stderr.write(f"fmt_one.py: {argv[0]} not found on PATH; skipped\n")
                continue
            argv[0] = program
            try:
                result = subprocess.run(
                    argv,
                    cwd=cfg.root,
                    capture_output=True,
                    text=True,
                    errors="replace",
                )
            except OSError as exc:
                sys.stderr.write(f"fmt_one.py: could not run {argv[0]}: {exc}\n")
                continue
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or "").strip().splitlines()
                reason = detail[0] if detail else f"exit {result.returncode}"
                sys.stderr.write(f"fmt_one.py: {fmt.run.split()[0]} failed on {rel}: {reason}\n")
        return 0
    except Exception as exc:  # noqa: BLE001 - a hook bug must not block work.
        sys.stderr.write(f"fmt_one.py: hook error, skipping: {exc}\n")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
