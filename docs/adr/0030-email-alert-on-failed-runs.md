# Email the operator when a run does not finish cleanly

## Context

On 2026-11-30 POMS never launched Submission 3187779 (the launch SSH to
`sbndgpvm04` was cut). The script waited 900 s for a `jobsub_job_id`, counted
the Submission as launched and exited 0, so cron mailed nothing; the dead
Submission blocked later launches until it was found by hand 12 hours later.

## Decision

`scripts/alert.py` mails the operator through `smtp.fnal.gov:25` with
`smtplib`. It fires on:

1. no `jobsub_job_id` after the wait (now 300 s, was 900 s);
2. a crashed `poms_auto_submit.py` or `window_recovery.py` run (exit 1);
3. a `window_recovery` outcome that returns exit 1.

Skipped runs (switch off, lock held) do not alert; the flock is released by the
kernel when a run dies, so a held lock means a run is still going. `--dry-run`
never mails. One mail per event, no dedupe or digest.

The mail names the campaign only. With a Submission id it carries that id and
its POMS link; without one it links the Campaign Stage page. The body is the
campaign log from the second-to-last `run start` marker of either script to
the end: the previous run and this one.

Subjects: `no jobsub_job_id after 300s`, `run failed: <ExcType: message>`,
`test launch failed: <ExcType: message>`, `window recovery run failed:
<ExcType: message>`, `window recovery <no_window | output_definitions_failed |
unsafe_test_overrides | recovery_failed>`, `window recovery --since <date>:
<reason>`.

## Seam

`alert.Alerter` is the one module the scripts talk to. `load_config` builds it
as `cfg["alert"]` from the ini and four cfg values (campaign_name, experiment,
role, log_file). A script calls `activate(dry_run)` after its logging is set up,
wraps its run in `guard(name)` (mails the exception, re-raises) and calls
`report(subject)` for a failure that is not an exception. The dry-run rule, the
exception text and the mail live only in the module.

`PomsSession` does not import it. It logs with `extra=`: `{"alert": subject,
"submission_id": id}` mails the event, `{"campaign_stage_id": id}` is kept for
the stage link. `Alerter` is a `logging.Handler` that reads those records.
Without an activated `Alerter` (a branch that has not ported it) the extras are
ignored.

The recipient is the ini's `[email] to`. A missing section, key or empty value
means no mail and no error; a failed send is logged and never raised.

The sender is `poms_auto_submit <noreply@fnal.gov>`. `sdas1@fnal.gov` forwards
to a Sussex mailbox whose Mimecast rejects any sender with local part `sdas1`
as spoofing (tested 2026-11-30: `sdas1@sbndgpvm05` and `sdas1@fnal.gov`
bounced; `root@`, `condor@` and `noreply@` arrived), so `mail` from a cron
user would bounce too.

## Consequences

- A run killed from outside (an external `timeout`, OOM, host reboot) cannot
  mail itself; only an in-process failure alerts.
- The POMS host is `pomsgpvm02` (`pomsgpvm01` has no such page).
- A Submission that POMS accepted but whose jobs fail later is not detected.
