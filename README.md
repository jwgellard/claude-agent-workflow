# agent-workflow

A Claude Code plugin for delegating work in Git repositories. It grew out of the CRPG project. I use one session to agree on a task, give workers separate worktrees and check their changes against the same contract. Agents helped write the implementation and tests.

The useful boundary is between a worker saying it finished and a change being ready to merge. Python checks the diff and runs the project's commands. A reviewer still has to decide whether the tests would catch the wrong behaviour. The project owner controls scope, external access, spending and integration.

## Try it without a model

Use Python 3.11 or newer and Git with worktree support. There are no packages to install. From this directory run

```sh
python examples/demo.py
```

The [example](examples/demo.py) adopts the workflow in a temporary Git repository. The tester specifies what happens to a buffer length just below, at and above an eight-byte boundary. The implementer first rounds down. The real verifier reports `FAIL` because a request for nine bytes gets eight. Rounding up fixes the allocation and the same tests give `PASS`.

The script then writes two synthetic usage records. A naive sum reports 0.25 for both runs together. Only one run has a price, so `oc.py spend` reports `INCOMPLETE`. This is a warning. It cannot enforce a spending limit when the provider omits prices.

Worker decisions and records are scripted. Adoption, Git operations, test commands and reporting run locally. The example uses one checkout with `--no-slots` and removes it afterwards. The [dispatch tests](scripts/tests/test_oc.py) exercise separate worktrees with a fake OpenCode executable.

## Install and adopt

Review [permissions and data handling](SECURITY.md) first. For interactive use you need Claude Code. OpenCode workers also need a configured OpenCode CLI and an approved provider. The [worker configuration](templates/opencode/opencode.json) contains an example small model. Check availability and pricing before enabling it.

From the plugin directory, replace `/path/to/agent-workflow` with the absolute path to this copy.

```sh
claude plugin validate /path/to/agent-workflow
claude plugin marketplace add /path/to/agent-workflow
claude plugin install agent-workflow@agent-workflow
```

Start a new Claude Code session at the top of a trusted Git project with at least one commit. Ask it to **adopt the agent workflow**, or run these commands there. Review the dry run before writing.

```sh
python /path/to/agent-workflow/scripts/adopt.py
python /path/to/agent-workflow/scripts/adopt.py --write
python /path/to/agent-workflow/scripts/workflow_config.py
```

Adoption creates settings, state, backlog and lesson files, OpenCode agents and worktree slots. It extends `.gitignore` and keeps existing agent files. Check any existing settings and slots. Use `--no-slots` to defer worktree creation. Configure [gates and protected paths](CONFIGURATION.md) before committing. A bare starter has **no test command**. After a gate change, compare the generated permissions in a disposable copy and merge them by hand. Commit the reviewed files before dispatching from that base.

## How a task moves

```mermaid
flowchart LR
    Owner -->|scope and approvals| Manager
    Manager -->|contract| Implementation
    Manager -->|same contract| Tester
    Implementation -->|diff| Verifier
    Tester -->|tests| Verifier
    Verifier -->|failure details| Manager
    Verifier -->|pass| Reviewer
    Reviewer -->|defects| Manager
    Reviewer -->|recommendation| Owner
```

Say **start working** to load the [manager instructions](docs/MANAGER.md). The manager writes a [contract and brief](docs/TEMPLATES.md), selects [roles and models](docs/MODELS.md), reviews evidence and records the next action in the project's handover. The [hooks](hooks/hooks.json) guard edits, format files, monitor context and restore the handover after compaction. They require project settings.

The [verifier](scripts/verify_task.py) checks ownership, gate commands, documentation slots, protected paths, golden files, test weakening, forbidden additions and optional document signatures. Some checks depend on configuration. Counts and patterns cannot prove a test is meaningful. [Lessons](docs/LESSONS.md) describes the failure modes.

## Development

```sh
python -m unittest discover -s scripts/tests
python -m compileall -q scripts examples
```

Use an isolated account or disposable development environment. The suite creates temporary repositories and processes. Rust formatting tests need `rustfmt`. Optional Atlas integration tests need `AW_ATLAS_PY` pointing at a trusted CRPG `tools/crpg-atlas/atlas.py`. For a parallel run use `python scripts/tests/run_all.py . 3`. Add a failing regression for changes to permissions, diff handling or dispatch, then run the full suite and example. Keep test records synthetic. Include OS, Python and Git versions in bug reports and redact logs.

The examples for [Rust](examples/crpg.toml) and [Godot](examples/godot.toml) assume project-specific tools. Adapt their commands and paths. Live CLI compatibility, provider pricing and provider retention policies can change independently of these tests.

## Licence

Agent Workflow is source-available under the [MIT licence with the Commons Clause v1.0](LICENSE).

You can use and modify the plugin internally, including to develop commercial products. Selling a copy under another name or charging for a hosted version requires separate permission. The restriction also covers paid products or services that derive all or a substantial part of their value from the software’s functionality. See the licence for the full definition of “Sell”.

This plugin grew out of [CRPG](https://github.com/jwgellard/crpg/tree/2c478eb8). Code already released there remains available under its [original terms](https://github.com/jwgellard/crpg/blob/2c478eb8/README.md#license). The external tools you install separately have their own licences.
