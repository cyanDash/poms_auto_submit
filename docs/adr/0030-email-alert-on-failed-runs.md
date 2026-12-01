# Email the operator when a run does not finish cleanly

## Context

A Submission POMS accepted but never launched (its launch SSH was cut) made
the script wait for a `jobsub_job_id`, count the Submission as launched and
exit 0, so cron mailed nothing. The dead Submission counted as in flight and
blocked later launches until it was found by hand.

## Decision

`scripts/alert.py` mails the operator through `smtp.fnal.gov:25` with
`smtplib`, and gives every handled failure its own exit code. A run that fails
no longer exits 0 behind a log line (the 11-30 pattern).

| Code | Mode | Mails |
|---|---|---|
| 1 | `crash`: unhandled exception, or a non-SAM bug in inference | first run of a streak |
| 10 | `output_definitions`: inference cannot succeed (`OutputDefinitionsError`); recovery finds none recorded; `window_recovery` outcome `output_definitions_failed` | first run of a streak |
| 11 | `recovery_failed`: `run_recovery.sh` failed for a non-SAM reason, nothing launched after the dataset reset, or a `window_recovery` outcome of `no_window`, `unsafe_test_overrides` or `recovery_failed` (`--since` errors too) | first run of a streak |
| 12 | `cleanup_failed`: an apply failure or a verification failure | first run of a streak |
| 13 | `unconfirmed_launch`: no `jobsub_job_id` after 300 s (was 900 s, unbounded on `main`) | every time |
| 14 | `launch_failed`: POMS marked a launch `LaunchFailed` (`submit_plan`, the combined launch and the Test Launch) | first run of a streak |
| 20 | `poms_unavailable`: the progress fetch got a non-2xx, also after a recovery's dataset reset | third run in a row |
| 21 | `sam_error`: a samweb call failed (inference, `run_recovery.sh` exit 2, 5 or 6) | first run of a streak |
| 22 | `straggler_failed`: the trailing job check or a `condor_rm` failed | third run in a row |

A run with several failures exits with the lowest code. A mode counts one run
per run that sees it; `failure_streaks` in the State File holds the streaks, and
a run that does not see a mode resets it. Skipped runs (switch off, lock held)
change nothing. A SAM failure is notified because SAM has not been seen to fail
transiently. A `condor_q` failure inside the snapshot is not a mode: the run
continues on POMS Status.

Modules log a failure with `extra={"failure": mode, "detail": text}` (detail
defaults to the exception) and never import `alert`; `Alerter` reads the
records. A test checks that every mode named in `scripts/` is in `alert.MODES`.

Skipped runs (switch off, lock held) do not alert; the flock is released by the
kernel when a run dies, so a held lock means a run is still going. `--dry-run`
never mails and writes no streaks, but still exits with the code.

The mail names the campaign only. With a Submission id it carries that id and
its POMS link; without one it links the Campaign Stage page. The body is the
campaign log from the second-to-last `run start` marker of either script to
the end: the previous run and this one.

## Seam

`alert.Alerter` is the one module the scripts talk to. `load_config` builds it
as `cfg["alert"]` from the ini and cfg values (campaign_name, experiment, role,
log_file, state_file). `poms_auto_submit.py` and `window_recovery.py` call `activate(dry_run)` after
their logging is set up, wrap their run in `guard(name)` (notes a crash,
re-raises) and return `finish()` as their exit code; `window_recovery` notes a
failed outcome with `note(mode, detail)`. The dry-run rule, the streaks, the exception text
and the mail live only in the module.

`PomsSession`, `recovery`, `cleanup` and `stragglers` do not import it. They
log with `extra=`; `{"campaign_stage_id": id}` is kept for the stage link and
`{"alert": subject}` mails an event at once (unused on this branch, which sends no milestone mails: the campaign has no end). Without an activated `Alerter`
(a branch that has not ported it) the extras are ignored. The root logger must
be at INFO or lower; `main()` sets INFO and a test pins it.

The recipient is the ini's `[email] to`. A missing section, key or empty value
means no mail and no error; a failed send is logged and never raised.

The sender is `poms_auto_submit <noreply@fnal.gov>`. A sender whose local part
is the recipient's own (`sdas1@...`) is rejected as spoofing by the Sussex
mailbox `sdas1@fnal.gov` forwards to, so `mail` from a cron user would bounce.

## Consequences

- A run killed from outside (an external `timeout`, OOM, host reboot) cannot
  mail itself; only an in-process failure alerts.
- A Submission that POMS accepted but whose jobs fail later is not detected.
- A streak is per mode: a second, different failure of the same mode while a
  streak runs is not mailed again. A run that returns early (a failed POMS
  fetch) does not reach the other checks and so resets their streaks.
- Exit codes reach cron only through a wrapper or `MAILTO`; the alert mail is
  the notification.
