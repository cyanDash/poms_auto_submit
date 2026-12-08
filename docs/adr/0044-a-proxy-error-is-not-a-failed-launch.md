# A proxy error from launch_jobs is not a failed launch

## Context

Since 2026-12-06 a `launch_jobs` call takes 6 to 15 minutes, and the proxy in
front of POMS gives up after 5 with `HTTP 502 Proxy Error`. POMS goes on
launching. Only when it is done does it list the Submission, raise the stage's
last split and set the Status. Tested live on 2026-12-07 on
`triton_scalability_test_EAF_NERSC` / `reco2_caf` (27304), with Test
Launches:

- every Submission launched behind a 502 was listed later (3190931, 3190935,
  3190938, 3190966, 3190972), and `last_split_test` rose by one for each;
- a launch that failed in POMS (`-Osubmit.sam_dataset` blank: `Error in
  config [submit]: n_files_per_job requires dataset`) also raised the count
  (5 -> 6, 6 -> 7) and showed `LaunchFailed` within about a minute of
  appearing;
- a launch POMS refused at once (input dataset blank, HTTP 400, nothing
  created) did not raise it.

Before this, a 502 was a crash: the script never learned the Submission,
a failed launch was not set back (ADR-0043), and its batch was skipped.

## Decision

On a 502 from `launch_jobs`, `PomsSession.submit_next_slice` reads the
stage's Submissions every 30 s for up to 300 s, looking for the one the call
made: not in the State File's `submissions` cache, and created no earlier
than 60 s before the call. (The time check is needed because a Test Launch
run never fills the cache.) It then follows that Submission like one from a
normal launch: a jobsub id means launched, `LaunchFailed` raises
`LaunchFailed`, so a normal run sets the last split back. If none appears in
300 s, the run logs `unconfirmed_launch` and raises; the next run takes the
count from POMS.

The launch log was considered as the failure signal, since POMS's Status
lagged at first; it was dropped because the Status turned out to follow
within a minute of the Submission being listed.

## Consequences

Confirmed live with submission 3190972 (raw output:
`docs/raw/launch_proxy_error_then_launchfailed_3190972.txt`): 502 at 5:00,
Submission found at 6:39, `LaunchFailed` at 6:49. A run can now take about
12 minutes per slice launched; the hourly cron leaves room for two.
A Test Launch does not set `last_split_test` back.

## On `new-split-window` (ported 2026-12-07)

Ported from main's `93a011b`. This branch keeps its own `last_split` and
does not read POMS's count (main's ADR-0042/0043 are not here), so:

- a Submission found after a 502 is handled like any launch: launched, it
  records the window and counts it; `LaunchFailed` is not counted and the
  next run retries the window; an empty-dataset launch (`EmptyDataset`,
  read from the launch log) is counted and skipped.
- if none appears in 300 s, the run still raises with `unconfirmed_launch`.
  The window is not recorded, so once that Submission finishes the next run
  launches the same window again. Check the stage's Submissions after an
  `unconfirmed_launch` mail.
