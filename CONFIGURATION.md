# Project configuration

## The settings file
```toml
[project]
name = "samplegame"            # OpenCode agents are <name>-implement, <name>-review, ...
main_branch = "master"

[slots]                   # worktrees that workers build in
dir = "../samplegame-slots"    # relative to the project root
build = [1]               # slots that may run a heavy build
docs = [2, 3]             # slots that never do
max_builds = 1            # heavy builds at once on this machine
generated = ["game/.godot/"]  # untracked output folders: never occupy a slot (default none)

[paths]                   # defaults shown; all relative to the root
state = "docs/PROJECT_STATE.md"
backlog = "tasks/BACKLOG.md"
tasks = "tasks"
lessons = "docs/LESSONS.md"
runs = ".agents"
adr = "docs/adr"          # decision records, searched by recall.py

[units]                   # what "one task = one unit" means; absent = no unit rule
pattern = "crates/{unit}"

[protected]               # changed only when a brief grants it (edits are blocked by the protect hook)
files = ["game/project.godot"]   # globs, see below
dirs = []                        # a folder and everything under it
goldens = []                     # globs

[tests]                   # what "a test was weakened" looks for
files = ["**/test_*.gd"]
case = '^\s*func test_'
assert = '\bassert'
skip = ''

[[format]]                # run by the fmt_one hook after an edit; none = no formatting
files = ["**/*.gd"]       # globs
run = "gdformat {file}"   # {file} = the edited file; run from the project root

[[gate]]                  # run in order by verify_task.py; placeholders are filled in (below)
name = "parse"
run = "godot --headless --path game --check-only --script {files}"
when = ["**/*.gd"]        # absent = always
timeout = 300
docs = false              # true = also runs in a docs slot

[[forbid]]                # a regex that must not appear on an ADDED line (verify_task.py "forbid")
name = "debug-print"
pattern = '^\s*print\('
files = ["game/**/*.gd"]  # globs the rule applies to
except = ["game/tools/**"]  # optional globs it does not

[[brief_section]]         # an extra section brief.py adds after the Interface; none by default
heading = "What the index knows"
run = "{python} tools/index.py brief {task_file}"  # its output is the section; also {task}, {scripts}
timeout = 60              # a command that fails or runs over leaves one line saying so

[checks]                  # verify_task.py
docsig = false            # true: changed docs need a signed, dated agent-log entry, prior entries stay
min_free_gb = 3           # less free disk than this is exit 2 before any gate runs; 0 = no check
```
`verify_task.py` reads this file from the PROJECT ROOT (`$AW_REPO`, else the main worktree of the slot),
never from the slot's copy, and `agent-workflow.toml` itself always needs a `protected:` grant. Its checks:
scope, gates, doc-only, protected, goldens, weakening (`[tests]`; none configured = ok, and it says so),
forbid, docsig. Gates run in the slot, in order, no shell, output captured, each with its `timeout` (the
whole process tree is killed; a timeout is a failure that says so); every failing gate is reported with
its seconds; a command that cannot start is exit 2; zero gates prints "no gates configured". The command
is split on spaces, `"..."`/`'...'` group, a backslash is an ordinary character (Windows paths survive).
A gate with `when` runs only if a changed file that still exists matches. Placeholders: `{files}` = all
those files as separate arguments (a whole argument), `{file}` = one run per file, `{unit}` = one run per
owned unit, `{python}` = the interpreter, `{scripts}` = this repository's `scripts/` folder. Gates see
`AW_BASE` (the changed-set base). In a docs slot (a number in `slots.docs`, or a brief `Route: doc-only`)
only gates with `docs = true` run, and `doc-only` fails if a changed file matches the `when` of a gate with
`docs = false` (a gate without `when` matches nothing). `scripts/extras/rust_asserts.py` is a Rust-only
gate command (`{python} {scripts}/extras/rust_asserts.py {files}`): new or changed tests must assert.
Patterns (`files`, `goldens`, `when`, `tests.files`) are globs anchored at the project root: `*` and
`?` stay inside one folder name, `**/` is any number of folders (also none), `**` at the end is
everything below; `Cargo.toml` is only the root one, `**/Cargo.toml` any. They ignore case on Windows.
`{unit}` in `[units] pattern` stands for one folder name. Required keys: `[project] name`, and
`name` and `run` of a gate, `files` and `run` of a format, `name`, `pattern` and `files` of a forbid, `heading` and `run` of a brief_section. Defaults are those shown, except
`main_branch = "main"`, `slots.dir = "../<name>-slots"` and `slots.build = [1]`.
Environment: `AW_REPO` (project root), `AW_TODAY` (pins the docsig date), `AW_SLOTS`, `AW_BRIEF`, `AW_VERIFY`, `AW_OPENCODE`,
`AW_OPENCODE_DB`, `AW_OPENCODE_LOG`, `AW_OC_START_GAP`, `AW_OC_LOCK_WAIT`, `AW_GO_CAP_5H`, `AW_GO_CAP_WEEK`,
`AW_GO_SPEND_OVERRIDE`, `AW_ALLOW_PROTECTED` (comma list), `AW_CONTEXT_WARN`, `AW_CONTEXT_STOP`.
An unknown key or a missing file is an error that names the key and the file. A project without
the file gets one clear message, never crpg's defaults.
