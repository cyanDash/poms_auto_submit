# Email the operator when a run does not finish cleanly or reaches a milestone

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
| 10 | `output_definitions`: inference cannot succeed (`OutputDefinitionsError`); recovery finds none recorded | first run of a streak |
| 11 | `recovery_failed`: `run_recovery.sh` failed for a non-SAM reason, or nothing launched after the dataset reset | first run of a streak |
| 12 | `cleanup_failed`: an apply failure or a verification failure | first run of a streak |
| 13 | `unconfirmed_launch`: no `jobsub_job_id` after 300 s (was 900 s, unbounded on `main`) | every time |
| 14 | `launch_failed`: POMS marked a launch `LaunchFailed` (ADR-0026) | first run of a streak |
| 15 | `migration_failed`: a definition's migration failed (log not clean, counts differ, job gone, definition missing or empty), no Kerberos ticket, or `do_migration` without `do_cleanup` | first run of a streak |
| 20 | `poms_unavailable`: the progress fetch got a non-2xx, also after a recovery's dataset reset | third run in a row |
| 21 | `sam_error`: a samweb call failed (inference, `run_recovery.sh` exit 2, 5 or 6) | first run of a streak |
| 22 | `straggler_failed`: the straggler check or a `condor_rm` failed | third run in a row |
| 23 | `migration_held`: a definition has files only on scratch, so its migration waits (expected for a while) | the 24th run in a row |

A run with several failures exits with the lowest code. A mode counts one run
per run that sees it; `failure_streaks` in the State File holds the streaks, and
a run that does not see a mode resets it. Skipped runs (switch off, lock held)
change nothing. A SAM failure is notified because SAM has not been seen to fail
transiently. A `condor_q` failure inside the snapshot is not a mode: the run
continues on POMS Status.

Modules log a failure with `extra={"failure": mode, "detail": text}` (detail
defaults to the exception) and never import `alert`; `Alerter` reads the
records. A test checks that every mode named in `scripts/` is in `alert.MODES`.

It also mails milestones, with the same body (each at most once; `milestones` in the State File remembers which; "POMS has no more splits" is not mailed once recovery has run, because every later run on the Recovery Dataset hits it again): the last slice submitted
(`max_splits reached: N of N slices submitted`), POMS running out of splits
early (`POMS has no more splits: ...`), a recovery submitted (`recovery
submitted: N slice(s) against <dataset>`), and everything done. Everything is
done when the last step has verified and is about to turn the switch off, so
the mail is sent just before that write. Without `do_migration` that step is
cleanup (`everything done: cleanup verified, switch turning off`); with it,
cleanup keeps the switch on and sends nothing, and the migration sends the mail
when every definition is verified in SBN (`everything done: migration verified,
switch turning off`). Cleanup and migration submit nothing to POMS, so there is
no "submitted" mail for them. With `do_cleanup` off nothing turns the switch off
and no done mail is sent.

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
log_file, state_file). A script calls `activate(dry_run)` after its logging is
set up, wraps its run in `guard(name)` (notes a crash, re-raises) and returns
`finish()` as its exit code. The dry-run rule, the streaks, the exception text
and the mail live only in the module.

`PomsSession`, `recovery`, `cleanup` and `stragglers` do not import it. They
log with `extra=`; `{"campaign_stage_id": id}` is kept for the stage link and
`{"alert": subject}` mails a milestone at once. Without an activated `Alerter`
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
- Exit codes are seen only by a cron wrapper; the alert mail is the notification.
