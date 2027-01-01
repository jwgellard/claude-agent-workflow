# Templates

The manager reads this file when it writes a task file, a brief or a review request. Workers never
read it: their brief carries what they need. Everything named like a project fact (a path, a test
command, a protected file) comes from the project's `agent-workflow.toml` or its own rules, never
from here.

## 1. Task file (the contract)

One file per task under the tasks folder (`[paths] tasks`), named `<ID>.md`. The contract in it wins
over any brief. Check the file does not exist before writing it.

```markdown
# <ID> · <title>
Status: proposed | approved | in progress | done
Kind: contract | implementation | tests | content | docs

## Goal
One or two sentences: what exists when this is done.

## Interface
The exact names, signatures, file formats or screens, copied into the brief unchanged.

## Behaviour
1. A numbered, testable statement. One behaviour per item.
2. ...

## Test
The command that proves it, and what it must print or return.

## Owns
- one path per line, bare, no comments (a comment after a path fails the scope check)

## Out of scope
What not to do, even if it looks helpful.

## Completion record
Filled in by the manager when the task merges: branch, commit, model, attempts, deviations.
```

## 2. Brief

`brief.py <ID>` prints a skeleton to standard output. Use `--out .agents/briefs/<ID>.md` after creating that directory; the
manager adds the judgment. `oc.py` refuses a brief that still holds a `<MANAGER:` placeholder. Keep it
under 150 lines plus the copied Interface.

```markdown
# Brief — <ID> · <title>
Route: <role> on <model> · Wave <n> · Slot <k> · Branch task/<ID>-<slug> · Attempt <n>
Contract: <task file> "Behaviour" and "Interface". The contract wins over this brief.

## Goal
## Files you own
- <path>, one per line, bare
Anything else fails the scope check. Ask instead.

## Read first, and nothing else unless you must
- the project's CLAUDE.md or AGENTS.md, and the task file sections named above
- <file>:<lines> — <why>

## Interface
Copied exactly from the contract.

## Example to follow
<path> — the existing implementation this task copies the shape of (follow-on tasks).

## Related memory
What recall.py found in the lessons, quoted; "None found" if empty.

## Acceptance — your stopping condition
- <the task file's Test command> and each gate command the project runs
Passing the tests that exist is not done. Done is every numbered Behaviour item with a test for it.

## Out of scope
## Stop and report instead of working around it if
the contract is ambiguous · a second unit is needed · a dependency is missing · a protected file or
golden would change · a test would have to be weakened.

## Size budget
About <n> lines plus tests. Far over budget is a signal to stop and report.

## Commit
`git add` your files and commit once as `<ID>: <summary>`. Never push, merge, rebase or switch branches.

## Report
Reply in the report format below, at most 40 lines.
```

Two standing rules for briefs:

- Tests-role briefs ("two keys", written from the contract by a different lab than the implementer) require a
  mutation proof. For each test the writer breaks the code it guards in a scratch edit (removes the check, flips a
  bound), confirms the test fails, restores the file byte-identical, and lists the mutation per test. A test with
  no failing mutation is reported, not kept silently.
- Before dispatch, a brief that adds a rule is checked against the existing tests and fixtures it will meet, and
  names every code path the rule must cover (including a dry-run path).

## 3. Worker report

```markdown
## Report — <ID> · attempt <n>
Status: done | partial | blocked
Summary: two or three sentences.
Files changed:
Acceptance: each command you ran, with its last line.
Contract coverage: each numbered Behaviour item and the test that proves it.
Readings: each question the contract did not settle, and the answer you chose.
Deviations from the brief, and why:
Issues hit: symptom (verbatim), cause, fix, test.
Repeated manual steps (tool candidates):
Questions for the manager:
```

## 4. Review request and verdict

Sent to a Claude `reviewer` or an OpenCode `<name>-review` worker (`oc.py ask --role review --diff <branch> QUESTION`).

```text
Review branch task/<ID>-<slug> in <slot> against <task file> "Behaviour". The verifier has already
passed: scope, gates, protected files and test weakening are checked, so do not repeat them. Report only
defects where the code or its tests violate the contract or would let a violation through: a wrong result,
a missing case, a test that passes for the wrong reason. No style, no suggestions, no speculative extras.
Do not edit anything. Reply with a verdict line, then a JSON array:
VERDICT: ready-for-pr | fix | reject
[{"file": "...", "line": N, "contract": "item", "severity": "high|medium|low", "summary": "one sentence"}]
```

## 5. Where the agents and hooks are

- Claude agents (architect, implementer, reviewer, bookkeeper): `<plugin root>/agents/*.md`, loaded by the plugin.
- OpenCode agents: `templates/opencode/` in the plugin; `adopt.py` fills them with the project's name and gate
  commands and writes them to the project's `opencode.json` and `.opencode/agents/<name>-<role>.md`. Every rule is
  `allow` or `deny` (a non-interactive run auto-rejects `ask`); the last matching rule wins; `execute` is always denied.
- Hooks: `<plugin root>/hooks/hooks.json`. They do nothing in a project without `agent-workflow.toml`.
  `protect.py` blocks edits to the project's `[protected]` files (the manager asks the user, then sets `AW_ALLOW_PROTECTED`);
  `fmt_one.py` runs the project's `[[format]]` commands; `context_meter.py` announces the context limits;
  `handover.py` re-prints the handover after a compaction.
