# Trust boundary

Use a disposable checkout with only the permissions and data needed for the task. Git worktrees share objects and refs. They do not isolate processes, credentials or the network. Never point a slot at a working directory you want to preserve. Dispatch can reset task branches, clean generated files and stop workers. OpenCode recovery can delete stale worker sessions associated with the slot.

Review project settings, hooks, briefs, executables and all generated agent permissions before use. A formatter, brief extension or verification command can execute project code. Verification reads settings from the main checkout but executes gates in the worker's slot. Running tests can itself modify files. Use a sandbox for code you do not trust.

Edit hooks cover specific Claude tools. A shell command may bypass those hooks. OpenCode rules block selected commands and tools but broad shell access remains for implementation and test workers. Path matching and test counts are checks for mistakes. They cannot authorise sensitive changes or establish intent.

Keep secrets out of prompts and the checkout. Treat briefs, events, transcripts, run summaries, command output and handovers as private. Check ignore rules before committing. Never commit provider credentials. Model calls can send code off the machine and incur costs. Agree on provider, data policy and spending first. An incomplete cost report cannot protect a budget.

Use separate test configuration. Avoid inherited `AW_*` overrides and inspect Git hooks. Run the optional Atlas suite only with a trusted external script. If process-tree termination fails, check for surviving worker processes before reusing a slot.
