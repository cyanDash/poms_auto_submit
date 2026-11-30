# Reaching max_splits triggers recovery like "no more splits"

2026-11-30, SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full: 100934 input files at 10k per split is 11 splits,
and `max_splits` was correctly 11. After the 11th slice `last_split == max_splits`, the script logged
"recovery: not done (max_splits reached before the splits were exhausted)" every hour for 17 hours. Only
raising `max_splits` to 12, so a launch could return "no more splits", started recovery (ADR-0010, ADR-0019).

The script cannot tell a cap equal to the real split count from a cap set below it, and a campaign run to
its configured count is the common case.

## Decision

`last_split >= max_splits` is treated as exhausted. `run()` evaluates recovery (`recovery_ready()`, then
`evaluate_and_run_recovery()`) in that case, after inferring Output Definitions, exactly as when POMS reports
no more splits. Not on a dry run. An operator who set `max_splits` low on purpose sets `do_recovery = 0`.

## Consequences

- The "recovery: not done (max_splits reached ...)" line is gone.
- ADR-0019's "intended: max_splits runs a fixed number of submissions" is reversed; opt out via `do_recovery`.
- A recovery run returns before cleanup; cleanup is evaluated next run (its gate needs recovery handled).
