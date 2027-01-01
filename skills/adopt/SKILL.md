---
name: adopt
description: Put the agent workflow into the current project, or check that it is in. Use when the user asks to adopt, install or set up the workflow or the manager-and-workers system in a project, or when start-working finds no agent-workflow.toml.
---

# Adopt the workflow into this project

The plugin's folder is `${CLAUDE_PLUGIN_ROOT}` (two folders above this skill's
base directory if that text arrives unreplaced). The script does the work:

```text
python "${CLAUDE_PLUGIN_ROOT}/scripts/adopt.py" [--kind KIND] [--name NAME] [--main-branch B] [--no-slots]
python "${CLAUDE_PLUGIN_ROOT}/scripts/adopt.py" ... --write
```

1. Look at the project first: its language, how it is built and tested, its test
   files, files that must not be changed by a worker. `ls "${CLAUDE_PLUGIN_ROOT}/examples"` lists the
   settings files for known kinds (`--kind godot` starts from `examples/godot.toml`); with no
   kind you get a bare starter.
2. Run it without `--write`. It is a dry run: it prints every file it would
   write, every line it would append to `.gitignore` and every slot worktree it
   would create, and changes nothing. Show the list to the user.
   - It refuses a folder that is not the top of a git repository (slots are git
     worktrees): `git init` and a first commit come first, and that is the
     user's decision.
   - It never overwrites a file; an existing one is reported as kept.
3. After the user agrees, run it again with `--write`. It never commits.
4. Fill in the settings file with the user: `[[gate]]` tables (the commands
   that prove a change works, with a timeout each), `[protected]` files,
   `[tests]` patterns, `[[format]]` and `[units]` if the project has them. Format and keys:
   `${CLAUDE_PLUGIN_ROOT}/CONFIGURATION.md` ("The settings file") and the examples. Gates
   inform review permissions. After changing gates, render the workflow in a
   scratch repository with the same settings and compare permissions. Merge
   any changes manually. Preserve custom agents and configuration.
5. Write the project's state file (what it is, how to build it, what is next)
   and tell the user to read and commit the new files.
6. Check the result: `python "${CLAUDE_PLUGIN_ROOT}/scripts/workflow_config.py"`
   prints `ok`, and a second `adopt.py` run says `NOTHING TO DO`.

When it is done, the user says "start working" to begin as the manager.
