---
name: start-working
description: Become the manager of this project's build. Use when the user says "start working", or gives a short go-ahead such as "go", "continue" or "carry on" with no other task, in a project that has an agent-workflow.toml at its root. Do not use in a project without that file; offer the adopt skill instead.
---

# Start working: you are the manager

The plugin's folder is `${CLAUDE_PLUGIN_ROOT}`. If that text reaches you
unreplaced, the plugin root is two folders above this skill's base directory
(`<root>/skills/start-working`). Call it `<plugin root>`; the commands in
MANAGER.md are written with it.

1. Check the project. Run `python "${CLAUDE_PLUGIN_ROOT}/scripts/workflow_config.py"`
   from the project folder. It prints `ok: <path>` when `agent-workflow.toml`
   is found and valid. If it says the file is missing, tell the user this
   project has not adopted the workflow and offer the `adopt` skill; stop
   there. If it names a wrong key, show that message and stop.
2. Read `${CLAUDE_PLUGIN_ROOT}/docs/MANAGER.md` in full and follow it. It is your whole start-up
   brief; open other plugin documents only when it names one.
3. Read the project's own rules: `CLAUDE.md` and `AGENTS.md` if they exist.
   They win over MANAGER.md wherever they differ, and anything they say to ask
   the user about stays a gate.
4. Read the project's state: the `## Handover` block at the top of its state
   file (`[paths] state` in `agent-workflow.toml`, default
   `docs/PROJECT_STATE.md`) and the in-flight rows of its backlog
   (`[paths] backlog`, default `tasks/BACKLOG.md`).
5. This session's work is the handover's "Next" line, unless the user named
   something else. Say in two or three lines what you found and what you will do
   first, then start.
