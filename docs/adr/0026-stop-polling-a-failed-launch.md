# Stop polling a launch POMS failed

## Context

POMS can accept a launch and then mark the Submission `LaunchFailed`. It never
gets a `jobsub_job_id`, so `submit_next_slice()` waited for one with no way to
notice (Run 3, Submission 3183139, 2026-11-19: set `LaunchFailed` 8 s after
launch, noticed 38 h later; the run held the lock all that time and every
other cron run skipped).

## Decision

1. While waiting for the jobsub id, `submit_next_slice()` reads the Status
   (the last `history` entry, named by `statusmap`) with the id. On
   `LaunchFailed` it stops waiting and raises `LaunchFailed`.
2. `submit_plan()` returns `SUBMITTED`, `EXHAUSTED` or `LAUNCH_FAILED`. On
   `LaunchFailed` the slice is not counted, the rest of the plan is not tried
   and the next run retries it. It logs the `launch_failed` failure mode (exit
   code 14, mailed; ADR-0025). Recovery treats it as a failed recovery submit.
3. A Test Launch logs the `LaunchFailed` as an error and returns.

POMS also fails a launch whose Input Dataset is empty. The `new-split-window`
branch counts that as a slice and moves on; here an empty slice is a fault, so
it is a plain `LaunchFailed`.

## Consequences

- A failed launch is retried every run; a slice whose launch always fails is
  mailed once per streak (ADR-0025) and blocks later slices until fixed.
- The jobsub-id wait is also capped at 300 s (ADR-0025), so a Submission POMS
  leaves in `New` no longer holds the lock either.

## Update (2026-12-07)

POMS counts a failed launch in `cs_last_split`, so "not counted" now means
the script sets `cs_last_split` back; see
`docs/adr/0043-last-split-comes-from-poms.md`.
