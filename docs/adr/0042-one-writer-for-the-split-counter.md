# One writer for the split counter

## Context

`last_split` and `max_splits` live twice, in `cfg` for the run and in the
State File for the next one. Three places wrote them and kept the two copies
in step by hand: `submit_plan` in the cron script, `run()` when POMS answered
"no more splits", and recovery when it switched the stage to the Recovery
Dataset (`persist_last_split` then `cfg["last_split"] = 0`, then
`_set_max_splits`). Recovery reached `plan_next_slices`, `submit_plan` and
`persist_last_split` with a lazy `from poms_auto_submit import ...`, and its
tests stubbed `poms_client` so the cron script could be imported. ADR-0021
deferred this cycle "until the recovery and cleanup steps are reworked";
they have been (ADR-0028 to 0033, 0040).

## Decision

`scripts/jobs/splits_accounting.py` is the only code that writes `last_split`
and `max_splits`, and it writes `cfg` and the State File together:

- `plan(cfg, session)`: the slices to submit, from a fresh Campaign Snapshot.
- `submit(cfg, session, plan)`: submits and counts each slice launched;
  returns `SUBMITTED`, `EXHAUSTED` or `LAUNCH_FAILED` as before.
- `mark_exhausted(cfg)`: POMS answered "no more splits", so
  `max_splits = last_split` (ADR-0040).
- `restart_for(cfg, session, dataset)`: the stage now reads a Recovery
  Dataset, so `last_split = 0` and `max_splits` is sized from it (ADR-0028).

The cron script and recovery call it; nothing imports the cron script any
more. Recovery still submits through the same path, so ADR-0012 holds, and
it still marks itself handled before `restart_for`, so the switch to the
Recovery Dataset stays the commit point.

`no_splits_left` stays defined in `campaign_snapshot.py`, unlike the plan
agreed in the design discussion (Q23), which moved it here. The snapshot needs
it, and `plan` needs the snapshot; defining it here would make the two modules
import each other. It only reads the counter, so the one-writer rule holds.
`splits_accounting` re-exports it.

`cfg` keeps its in-memory copy, so readers (`campaign_snapshot.py`,
`stage_wrap_up.py`, the log lines) are unchanged.

## Consequences

- The import cycle and the `poms_client` stub in `test/test_recovery.py` are
  gone.
- Slice submission is tested without the cron script
  (`test/test_splits_accounting.py`).
- `persist_switch` is still in the cron script, used only by tests; the
  switch is written by Stage Wrap-up (ADR-0040).
