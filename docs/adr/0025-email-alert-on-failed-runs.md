# Email the operator when a run does not finish cleanly or reaches a milestone

## Context

A Submission POMS accepted but never launched (its launch SSH was cut) made
the script wait for a `jobsub_job_id`, count the Submission as launched and
exit 0, so cron mailed nothing. The dead Submission counted as in flight and
blocked later launches until it was found by hand.

## Decision

`scripts/alert.py` mails the operator through `smtp.fnal.gov:25` with
`smtplib`. It fires on:

1. no `jobsub_job_id` after the wait (capped at 300 s; it was unbounded);
2. a crashed run or test launch (exit 1).

It also mails milestones, with the same body: the last slice submitted
(`max_splits reached: N of N slices submitted`), POMS running out of splits
early (`POMS has no more splits: ...`), a recovery submitted (`recovery
submitted: N slice(s) against <dataset>`), and everything done. Everything is
done when cleanup has verified and is about to turn the switch off, so the mail
is sent just before that write (`everything done: cleanup verified, switch
turning off`). Cleanup retires files in SAM and submits nothing, so there is no
separate cleanup-submitted mail. With `do_cleanup` off nothing turns the switch
off and no done mail is sent. When a migration step exists, "everything done"
moves to its end.

Skipped runs (switch off, lock held) do not alert; the flock is released by the
kernel when a run dies, so a held lock means a run is still going. `--dry-run`
never mails. One mail per event, no dedupe or digest.

The mail names the campaign only. With a Submission id it carries that id and
its POMS link; without one it links the Campaign Stage page. The body is the
campaign log from the second-to-last `run start` marker to the end: the
previous run and this one. Subjects: `no jobsub_job_id after 300s`,
`run failed: <ExcType: message>`, `test launch failed: <ExcType: message>`.

The recipient is the ini's `[email] to`. A missing section, key or empty value
means no mail and no error; a failed send is logged and never raised.

The sender is `poms_auto_submit <noreply@fnal.gov>`. A sender whose local part
is the recipient's own (`sdas1@...`) is rejected as spoofing by the Sussex
mailbox `sdas1@fnal.gov` forwards to, so `mail` from a cron user would bounce.

## Seam

`alert.Alerter` is the one module the scripts talk to. `load_config` builds it
as `cfg["alert"]` from the ini and four cfg values (campaign_name, experiment,
role, log_file). `main()` calls `activate(dry_run)` after its logging is set
up and wraps its run in `guard(name)` (mails the exception, re-raises); the
dry-run rule, the exception text and the mail live only in the module.

`PomsSession` does not import it. It logs with `extra=`: `{"alert": subject,
"submission_id": id}` mails the event, `{"campaign_stage_id": id}` is kept for
the stage link. `Alerter` is a `logging.Handler` that reads those records.

## Consequences

- A run killed from outside (an external `timeout`, OOM, host reboot) cannot
  mail itself; only an in-process failure alerts.
- A Submission that POMS accepted but whose jobs fail later is not detected.
