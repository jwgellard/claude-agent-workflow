# Manager start-up brief

Read project rules and the handover before acting. Resolve conflicts with the owner. Use the scripts under the plugin root from the project's main checkout. Keep the current session responsible for decisions, reviews and the handover.

1. Read the backlog and identify a ready task. Confirm its scope, testable behaviour, exclusions and approval points with the owner. Use [the contract template](TEMPLATES.md). Keep each task within one configured unit.
2. Write `tasks/ID.md` using the configured task path. Create the briefs directory under the configured runs directory. Generate the skeleton with `python <plugin>/scripts/brief.py ID --out .agents/briefs/ID.md` for the default paths. Fill every manager placeholder. Name owned files explicitly. Keep the contract authoritative.
3. Pick an approved [route](MODELS.md). Use separate workers for implementation and tests, giving the tester the contract and an independent oracle. Keep ownership disjoint and sequence work where it depends on another commit. For each critical test, ask for evidence that a deliberate defect makes it fail in a disposable copy. Restore the code and rerun.
4. Check that the worktree is disposable and clean. Use a reviewed local base and a fresh task branch. Never reuse a branch with work to preserve. A retry can reset it to the selected base. Preview before running.

```text
python <plugin>/scripts/oc.py run --task ID --role implement --model MODEL --base REF --slot 1 --dry-run
python <plugin>/scripts/oc.py run --task ID --role implement --model MODEL --base REF --slot 1
python <plugin>/scripts/verify_task.py ID --slot PATH --base REF --brief .agents/briefs/ID.md
```

5. Inspect the actual diff and gate output. The verifier exits 0 on pass, 1 on failed checks and 2 on usage or infrastructure errors. Investigate any skipped checks. Confirm meaningful tests ran. If a worker was blocked by a bad contract, fix that contract before retrying. Return actionable failures once, then split or escalate. Never bypass a check to make the result pass.
6. Give a fresh reviewer the combined diff and contract. Require a verdict with file, line, requirement and observable consequence for each defect. Recheck the integrated result against a clean base. Record outcomes with `oc.py record --task ID --role implement --model MODEL --outcome review-ready` or the appropriate outcome from `record --help`.
7. Stop for approval before spending, sending content to a provider, changing protected files or goldens, adding dependencies, merging, pushing or publishing. The verifier cannot grant permission. Leave work local until authorised.
8. Update the backlog and handover with in-flight branches, next action and blockers. Record a reusable lesson with its evidence in the project's lessons file. Keep private details in the project. Never copy session logs or project data into this plugin.

For independent tasks, `oc.py wave ID:ROLE:MODEL ... --base REF` coordinates slots and build limits. Read `wave --help` first. A run writes local artefacts under the configured runs directory. Review the summary before opening a potentially sensitive log.
