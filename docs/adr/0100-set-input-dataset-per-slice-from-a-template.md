# Set the stage's Input Dataset per slice from a template

## The problem

Submitting a slice used to mean launching against whatever Input Dataset the
stage already had, leaving POMS to divide it with the stage's split type. For
a stage fed pre-built per-slice datasets, the split types must be cleared:
POMS's launch otherwise failed creating its own definition through the SAM
`api/definitions/create` call (HTTP 400, observed on the AR23 plus campaign).
Slices are then SAM definitions built by hand, one per submission, named
`<input>_slice<n>_files<k>`. Nothing set the stage to them.

## Decisions

- **`[decision] input_dataset_template` is required, with no fallback.**
  `load_config` raises a `ValueError` naming the key if it is missing, or if
  the value has no `{n}` placeholder. A silent fallback would submit every
  slice against the same dataset.
- **`submit_plan()` sets the dataset before each submission.** It calls the new
  `PomsSession.set_input_dataset()` with the template filled with
  `cfg["last_split"]`, which counts submitted slices and so is the next
  0-indexed slice number. `last_split` is persisted after each success, as
  before. `--dry-run` logs the dataset names it would use and makes no POMS
  call.
- **`set_input_dataset()` leaves `cs_last_split` alone**, unlike
  `set_recovery_input_dataset()`. With the split types cleared, POMS's own
  split counter has no meaning for these stages.
- **Recovery keeps its dataset.** `recovery.py` switches the stage to the
  Recovery Dataset and then calls `submit_plan(..., set_input_dataset=False)`.
  Without that, the slice template would overwrite the Recovery Dataset.
- **Recovery reads the full Input Dataset, not the stage's.** The stage's
  dataset is only the last slice, so recovery would check that slice alone.
  `run_recovery.sh` gets the template up to `_slice{n}` instead
  (`<input>_slice{n}_files10000` -> `<input>`; `full_input_dataset()`), and
  the Recovery Dataset is named after `<input>`. With `do_recovery` on, a
  template without `_slice{n}` is refused at config load.
- **Test launches do not use the template.** A Test Launch is outside the
  planning machinery and never reaches `submit_plan()`. The operator sets the
  stage's dataset by hand before one.

## Consequence

Every ini needs the key, including those for stages that still split
automatically. For those, set a template naming datasets that exist, or keep
using a branch from before this change. Slice datasets must exist for all
`last_split` values below `max_splits`.

## Update (2026-12-07): merged with main up to ADR-0041

Renumbered from 0022, which main uses for the Kept Worker; this branch's
copy of "stop polling a failed launch" was dropped for main's ADR-0026.
Main now reads the stage's dataset in two more places, and both take the
full Input Dataset from the template instead (`output_definitions.
full_input_dataset`; the stage's dataset when the template has no
`_slice{n}`): Output Definition inference (ADR-0023) and the completion in
the stalled-jobs mail (ADR-0039). Main's ADR-0042 to 0044 (the last split
from POMS) are not merged: with the split types cleared, POMS's split count
means nothing here.

## Update (2026-12-07): after recovery

Once Stage Wrap-up could start recovery at `max_splits`, recovery became
reachable here, and a run after it moved the stage off the Recovery Dataset
onto `<template>_slice1` and launched an original slice again: recovery
resets `last_split` to 0, and with no split type `max_splits` was left at
the original count. Now:

- once recovery is handled, `run()` does not apply the slice template, so
  the stage keeps the Recovery Dataset (a dry run says so);
- with no split type, recovery sets `max_splits` to 1, since POMS launches
  the whole Recovery Dataset in one Submission. A failed recovery launch is
  retried by the next run against the same dataset.

## Update (2026-12-07): no split type, enforced

Campaigns on this branch never run with a split type. So:

- recovery sets `max_splits` to 1 whatever the split type; main's
  `nfiles(N)` sizing (ADR-0028) and its SAM count are gone here;
- before submitting, each run reads the stage and, if `cs_split_type` is
  set, submits nothing and fails with `split_type_set` (exit 16, mailed at
  once), naming the split type to clear. A failed read skips the run as
  `poms_unavailable`. A dry run checks too; a Test Launch does not (it uses
  `test_split_type`, set by hand). The read is one `show_campaign_stages`
  call, only in runs that would submit.
