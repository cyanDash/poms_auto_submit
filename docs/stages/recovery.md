# Recovery

The first Stage Wrap-up step (`do_recovery = 1`): resubmit the input files that
never produced every output. Terms are defined in
[CONTEXT.md](../../CONTEXT.md); the design is in ADR-0010 to 0012, 0028, 0029
and 0040.

## Workflow

![Recovery workflow](img/recovery.svg)

**When it starts.** Every Stage Wrap-up step waits for the same gate: no
splits left (see [submission](submission.md)), POMS lists at least one
Submission, and nothing is running per `condor_q`, at any percent done. While
it waits the log says `wrap-up: a submission is still running per condor_q --
waiting` or `wrap-up: no submission history yet -- waiting`. A DAG that has
left `condor_q` does not hold the gate, whatever its POMS Status (ADR-0041).

**What it does**, in one Run:

1. Reads the depth-one Output Definitions recorded in the State File. It
   never infers them itself.
2. Runs `scripts/recovery/run_recovery.sh`. It builds the Recovery Dataset
   `<input_dataset>_<campaign_name>_recovery_campaign`: the inputs that are not
   a parent of a file in *every* depth-one definition. If more than 98 % of the
   inputs are complete, no recovery is needed: `recovery: no recovery needed
   (output/input ratio: ...)`, recovery is marked handled, and cleanup starts
   on the next Run.
3. Otherwise (`recovery: needed ... -- dataset=...`) it raises the stage's
   `-Osubmit.memory=` to 1.5 times (rounded up to whole GB; recorded as
   `recovery_memory`, so a retry never raises it twice), then switches the
   stage's Input Dataset to the Recovery Dataset and resets POMS's Last Split
   to 0. For a `data` campaign, `run_recovery.sh` has already started
   prestaging the Recovery Dataset from tape, detached, so the Run does not
   wait for it (log: `logs/<campaign_name>/recovery_<campaign_stage_id>_prestage.log`).
4. The switch is the commit point: `recovery_handled` becomes true, `last_split`
   goes to 0 and `max_splits` becomes the number of slices the Recovery Dataset
   needs (its file count over N for an `nfiles(N)` split; otherwise it stays).
5. Submits the recovery slice(s) and mails `recovery submitted: N slice(s)
   against <dataset>`.

**What ends it.** Recovery runs once per stage. After it, the stage submits
from the Recovery Dataset like any other, and when those splits are used up
Stage Wrap-up starts again and goes on to cleanup. A Run that does recovery
does nothing else. Recovery alone never turns the switch off: with
`do_cleanup` and `do_migration` both off, the stage stays on after recovery.

### What you see in the log

The Run that started recovery in `SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full`
(2026-11-30): POMS answered "no more splits", 94 % of the inputs had every
output, so the stage was switched to the Recovery Dataset and one recovery
slice went out. The next Runs logged the progress of submission 3187925
until wrap-up started again.

```
2026-11-30 12:00:10,646 INFO ===== poms_auto_submit run start =====
2026-11-30 12:00:10,926 INFO Starting new HTTPS connection (1): pomsgpvm02.fnal.gov
2026-11-30 12:01:43,677 INFO decision: submit 1 slice(s) (in_flight=0 target=1 remaining_splits=1) subgroup=['pro']
2026-11-30 12:01:43,684 INFO updating stage params: {'-Osubmit.subgroup=': 'pro'}
2026-11-30 12:01:48,244 INFO launch_jobs: no more splits in this campaign stage -- treating as complete
2026-11-30 12:01:48,244 INFO submit_next_slice returned no submission (campaign stage exhausted) -- stopping further slice submissions this run
2026-11-30 12:03:42,063 INFO recovery: needed (output/input ratio: 0.94 <= 0.98) -- dataset=data_SBND2026A_gen2_BNB-Run1_v10_14_02_02_reco1_sbnd_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_recovery_campaign
2026-11-30 12:03:42,110 INFO set recovery input dataset=data_SBND2026A_gen2_BNB-Run1_v10_14_02_02_reco1_sbnd_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_recovery_campaign, cs_last_split=0 for campaign_stage_id=27292
2026-11-30 12:05:11,930 INFO decision: submit 1 slice(s) (in_flight=0 target=1 remaining_splits=12) subgroup=['pro']
2026-11-30 12:05:11,943 INFO updating stage params: {'-Osubmit.subgroup=': 'pro'}
2026-11-30 12:05:27,461 INFO submitted new slice: submission_id=3187925
2026-11-30 12:05:27,461 INFO Getting job id...
2026-11-30 12:06:04,572 INFO jobsub_job_id=72952387@jobsub03.fnal.gov
2026-11-30 12:06:04,576 INFO recovery: submitted 1 slice(s) against recovery dataset=data_SBND2026A_gen2_BNB-Run1_v10_14_02_02_reco1_sbnd_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_recovery_campaign
2026-11-30 12:06:04,576 INFO ===== poms_auto_submit run end =====
```

### Stalled Submissions before recovery

Once no splits are left, a live DAG with 50 or fewer unfinished jobs is a
Straggler, tracked in the State File's `stragglers` section.

- **A recovery follows** (`do_recovery` on, not yet handled): a Straggler
  whose unfinished count fails to drop by 5 for 3 Runs is removed with
  `condor_rm` (`submission N has been removed for stalling`). Its inputs land
  in the Recovery Dataset.
- **No recovery follows**: it is never removed. After 6 Runs with no job
  finished it is mailed once (`no job progress: submission N: ... no progress
  for the last H hour(s), outputs X% complete`), asking "Stop the
  submission?" (outputs at or above 98 %) or "Resubmit with higher
  resources?" (below). The decision is yours: the stage waits for it, since
  wrap-up needs nothing running.

## Troubleshooting

| Symptom | Cause | What to do |
|---|---|---|
| Wrap-up keeps logging `a submission is still running per condor_q -- waiting` | A DAG is still in the queue. | Look at the progress lines of that Run. If it is stuck with many jobs (more than 50 unfinished, so no Straggler mail), decide yourself: wait, or `condor_rm` it. |
| `submission_id=N is a trailing job ... outside the 72h window -- not tracked, remove it manually if it is stuck` | POMS no longer lists it in the window, so it is not tracked. | Check it with `condor_q`; remove it by hand if it is stuck. |
| Mail `trailing job removal failed` | `condor_rm` failed 3 Runs in a row. | Remove it by hand (`jobsub_rm`/`condor_rm` with the jobsub id from the mail). |
| `recovery: no usable output definitions recorded -- will retry next run` | No depth-one definition is recorded (inference failed). | See the inference row in [submission troubleshooting](submission.md#troubleshooting). The Run ends here; cleanup and migration wait. |
| Mail `SAM error` from recovery | `run_recovery.sh` exited 2, 5 or 6: a `samweb` call failed. | Nothing; the next Run retries. If it repeats, run the failing `samweb` command from the log by hand. |
| Mail `recovery failed: run_recovery.sh ...` | Another script error. | Read the stderr in the log. Fix and let the next Run retry. A Recovery Dataset that already exists is reused. |
| `recovery: could not raise the memory` or `could not switch the stage to the recovery dataset` | POMS refused the update. | Nothing was switched; the next Run retries everything. |
| Mail `recovery failed: nothing launched after the dataset reset` | POMS answered "no more splits" right after the switch. | Recovery is already handled; check the stage's dataset and Last Split in POMS. The next ordinary Runs submit when POMS has splits. |
| Recovery should be evaluated again | `recovery_handled` is true, so wrap-up passes straight to cleanup. | See below. |

### Re-evaluating recovery

Set `"recovery_handled": false` in `logs/<campaign_name>/state_<ini name>.json`
(or delete the key). The next Run that passes the gate runs recovery again.

Recovery reads the stage's current Input Dataset. Once it has switched the
stage to the Recovery Dataset, a re-run makes a recovery dataset of that
Recovery Dataset. This is redundant: the Recovery Dataset is a SAM dimension,
so it already shrinks as its input files gain children in every Output
Definition.
