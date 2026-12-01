# Stop polling a launch POMS failed

## Context

POMS can accept a launch and then mark the Submission `LaunchFailed`. It never
gets a `jobsub_job_id`, so `submit_next_slice()` waited for one with no way to
notice, holding the run's lock while every later cron run skipped.

## Decision

1. While waiting for the jobsub id, `submit_next_slice()` reads the Status
   (the last `history` entry, named by `statusmap`) with the id. On
   `LaunchFailed` it stops waiting and raises `LaunchFailed`.
2. `submit_plan()` returns `SUBMITTED`, `EXHAUSTED` or `LAUNCH_FAILED`. On
   `LaunchFailed` the slice is not counted, the rest of the plan is not tried,
   and the next run retries it. `run()` starts recovery only on `EXHAUSTED`;
   recovery treats `LAUNCH_FAILED` as a failed recovery submit.
3. A Test Launch logs the `LaunchFailed` as an error and returns.

An empty Input Dataset is a plain `LaunchFailed` here.
