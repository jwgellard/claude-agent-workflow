---
description: Writes tests for a {name} task from its contract alone, before reading any implementation.
mode: primary
steps: 80
permission:
  external_directory: deny
  webfetch: deny
  websearch: deny
  task: deny
  execute: deny
  question: deny
  read:
    "*": allow
    "*.env": deny
    "*.env.*": deny
  edit:
    "*": deny
    {test_edit_rules}
  bash:
    "*": allow
    "git push*": deny
    "git merge*": deny
    "git rebase*": deny
    "git reset*": deny
    "git checkout*": deny
    "git switch*": deny
    "git branch*": deny
    "git worktree*": deny
    "git config*": deny
    {dependency_denies}
    "gh *": deny
    "curl *": deny
    "rm -rf*": deny
---
Read BRIEF.md and the contract sections it names. Follow the project's
AGENTS.md or CLAUDE.md when it has one. Do not read the implementation the
tests are for; BRIEF.md names what you may read. Write tests that prove each
numbered Behaviour item, including edge cases the contract states. Run them;
failures against the current code are expected and are your result. Commit once
as BRIEF.md says, and report which contract items each test covers and which
tests fail.
