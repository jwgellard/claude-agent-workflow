# Routing and recorded cost

The manager chooses a route. The dispatcher accepts an explicit model identifier. No ranking guarantees quality, availability or price.

| Task | Starting point | Evidence to require |
|---|---|---|
| Architecture or uncertain interface | Claude architect | Decision and alternatives reviewed by the owner |
| Bounded change | OpenCode implement or Claude implementer | Diff restricted to the brief and passing gates |
| Tests | Separate tests worker, ideally a different provider if authorised | Contract cases and an intentional failing mutation |
| Review | Read-only review worker or Claude reviewer | Defects tied to the contract |
| Context gathering or bookkeeping | Scout, grunt or Claude bookkeeper | Source locations or a reviewed documentation diff |

Claude subagents inherit the session model. OpenCode IDs and aliases in [the dispatcher](../scripts/oc.py) are compatibility rules. Confirm them locally. The wave scheduler limits concurrency for the `opencode/` prefix and caps simultaneous runs per model. These are scheduling choices.

`oc.py stats` groups local records. Two attributed failures among the last four runs flag a possible demotion. Promotion candidates need at least five runs. Compare task mix, role, retries and reviewer outcomes before changing routes. A refusal or infrastructure failure is separate from an incorrect implementation.

`oc.py spend --json` summarises local `opencode-go/` records over rolling five-hour and seven-day windows. Example limits are 5 and 20 in provider cost units. Set `AW_GO_CAP_5H` and `AW_GO_CAP_WEEK` locally. The guard adds a reservation before dispatch. Selected models also have a spacing rule. Do not enable the override without authorisation.

A missing or zero cost with token use increments `unpriced_runs`. The total still covers only recorded amounts. Other projects, providers, missing records and concurrent work can make it incomplete. Stop paid dispatch and check provider billing whenever prices are uncertain. See [the regression](../scripts/tests/test_oc.py) named `test_2b_runs_with_tokens_and_no_cost_are_reported_unpriced`.
