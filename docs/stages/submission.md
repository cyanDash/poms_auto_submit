# Submission

How a Run decides whether to submit a slice, and what to do when it goes wrong.
Terms (Run, Submission, Slice, State File, ...) are defined in
[CONTEXT.md](../../CONTEXT.md).

## Workflow

![Submission workflow](img/submission.svg)

Every hour cron starts a Run for one ini. The Run:

1. **Checks the gates.** It skips at once when the State File's `switch` is
   off (`switch is off in ..., skipping this run`) or when the previous Run
   still holds the lock (`previous run still active (lock held), skipping this
   run`). A manual run started while the cron Run holds the lock is skipped
   the same way.
2. **Reads POMS.** It takes the stage's Last Split (`cs_last_split`) from
   POMS, then the Campaign Snapshot: every Submission in POMS's window plus
   its `condor_q` progress. If POMS cannot be read, the Run is skipped and the
   next one retries; the mail (`POMS unavailable`) goes out only after 3 such
   Runs in a row.
3. **Infers the Output Definitions, once** (only with `do_recovery`,
   `do_cleanup` or `do_migration` on). It tries as soon as a Submission that is
   not a test one is at least 50 % done. At that point some outputs may not be
   in SAM yet, so a failed try logs nothing and is repeated the next Run; a
   success logs `output definitions: recorded early, N definition(s)`. If they
   are still not recorded when no splits are left, a failed try is logged as an
   error and mailed (`output definitions cannot be inferred`). Recovery,
   cleanup and migration only read the recorded names (see
   [Output Definitions](#output-definitions)).
4. **Plans the slices.** A Submission is in flight while `condor_q` shows its
   DAG below `pct_complete_threshold`. The Run submits enough slices to bring
   the in-flight count up to 1, or 2 with `submit_two_slices`, never past
   `max_splits`. The log line is `decision: submit N slice(s) (in_flight=...)`.
   One slice at a time may hold the `pro` subgroup.
5. **Submits.** Each `launch_jobs` call is followed until POMS gives the
   Submission a jobsub id; the Run then counts it (`last_split` + 1).
6. **Hands over.** With no slice to plan and no splits left, the Run goes to
   Stage Wrap-up: [recovery](recovery.md), then [cleanup](cleanup.md), then
   the [SBN migration](migration.md), each only when its `do_*` flag is on.

Things that end the submitting:

- `last_split` reaches `max_splits`: mail `max_splits reached: N of N slices
  submitted`.
- POMS answers "no more splits" first: mail `POMS has no more splits: ...`.
  The Run sets `max_splits = last_split` in the State File, so from then on the
  stage has no splits left.

`last_split` is POMS's Last Split, read every Run; the State File only keeps a
copy. `max_splits` comes from the ini until the State File holds one (after
"no more splits", or after recovery sizes it from the Recovery Dataset); from
then on the State File's value wins.

### What you see in the log

`logs/<campaign_name>/poms_auto_submit.log`. A Run that submits one slice
(`SBND2026A_Gen2_Run1_OffBeamLight_Data_Respin_Full`, 2026-11-24,
`submit_two_slices = 1`):

```
2026-11-24 11:00:08,772 INFO ===== poms_auto_submit run start =====
2026-11-24 11:00:08,986 INFO Starting new HTTPS connection (1): pomsgpvm02.fnal.gov
2026-11-24 11:00:42,763 INFO progress: submission_id=3185106 status=Running completion_%=99.98 jobsub_job_id=94531221@jobsub02.fnal.gov subgroup=pro
2026-11-24 11:00:43,520 INFO progress: submission_id=3185257 status=Running completion_%=86.10 jobsub_job_id=94554886@jobsub02.fnal.gov subgroup=pro
2026-11-24 11:00:43,984 INFO progress: submission_id=3185278 status=Running completion_%=68.81 jobsub_job_id=31056663@jobsub05.fnal.gov subgroup=None
2026-11-24 11:00:43,984 INFO decision: submit 1 slice(s) (in_flight=1 target=2 remaining_splits=1) subgroup=['pro']
2026-11-24 11:00:43,999 INFO updating stage params: {'-Osubmit.subgroup=': 'pro'}
2026-11-24 11:00:46,077 INFO submitted new slice: submission_id=3185431
2026-11-24 11:00:46,077 INFO Getting job id...
2026-11-24 11:01:07,838 INFO jobsub_job_id=94572372@jobsub02.fnal.gov
2026-11-24 11:01:07,842 INFO ===== poms_auto_submit run end =====
```

Only 3185278 is in flight: the two others are past `pct_complete_threshold`
(70), so one slot is free, and the `pro` slot too.

### Output Definitions

The Output Definitions are the SAM definitions of the stage's outputs, one per
Output Tier. They are inferred from the metadata postscript in the launch
command and cross-checked against file lineage (ADR-0023), then recorded in the
State File's `output_definitions` section and never inferred again.

Look them up for any stage, without an ini and without writing anything
(after `source setup.sh`):

```bash
python scripts/show_output_definitions.py --campaign <campaign_name> --stage <campaign_stage_name> [--all-tags]
python scripts/show_output_definitions.py --submission <submission_id> [--all-tags]
```

POMS hides the stages of inactive campaigns, so a finished campaign may not
be found by name; `--submission` needs only a Submission id.

It prints the steps of the inference (launch command, input dataset, lineage
tags, Test Launch tags, postscript patterns, candidates, verification,
classification, result), each with the tags it keeps and drops and why, then
each definition's depth, tier and file count. `--all-tags` also lists every
lineage tag with the newest `create_date` seen for it and whether it was
accepted, rejected (another campaign's) or ignored (a Test Launch tag). A Run
that infers them logs the same steps at INFO, prefixed `output definitions:
step N`.

The software version is `--mdappversion`, else `MT_PROJECTVERSION`, else the
version of the `sbndcode`/`icaruscode` setup in the launch command; step 1
says which. If the postscript cannot be read, a tag is this stage's when it
carries the production name (leading `test_` ignored) or `MT_SAMPLE`, next to
the version (`<name>_<version>` or `<sample>_<version>`); step 8 shows the
scope used. With none of name, sample and version known, nothing is recorded.

### The State File

The State File is the central store of everything the script knows about the
stage: what it has submitted, what it has learned, and how far Stage Wrap-up
has gone.

`logs/<campaign_name>/state_<ini name>.json` is written by the script alone;
the troubleshooting below says when to edit it by hand. The State File of
`SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full` after its last Run
(2026-12-02), with 2 of its 16 cached Submissions and 1 of its 3 migration
records shown:

```json
{
  "submissions": {
    "3186326": {"jobsub_job_id": "31093176@jobsub05.fnal.gov", "subgroup": "test"},
    "3188092": {"jobsub_job_id": "30908378@jobsub04.fnal.gov", "subgroup": "pro"}
  },
  "last_split": 1,
  "output_definitions": [
    {"name": "data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_caf_sbnd", "depth": 1},
    {"name": "data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_flatcaf_sbnd", "depth": 1},
    {"name": "data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_histreco2_sbnd", "depth": 1}
  ],
  "stragglers": {},
  "recovery_handled": true,
  "failure_streaks": {},
  "cleanup": {
    "plan_path": "configs/../logs/SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full/cleanup_plan_Gen2_Run1_BNBLight_Data_Respin_Full.json",
    "done": [
      "data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_flatcaf_sbnd",
      "data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_caf_sbnd",
      "data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_histreco2_sbnd"
    ],
    "finished": true
  },
  "migration": {
    "data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_caf_sbnd": {
      "host": "sbndgpvm04.fnal.gov",
      "session": "sbnmig_72cfb4a42d37",
      "log": "/exp/sbnd/app/users/sbndpro/mcp/SBND2026A/poms_auto_submit/logs/SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full/migration/data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_caf_sbnd.log",
      "status": "done"
    }
  },
  "switch": false
}
```

- `submissions`: each Submission's jobsub id and subgroup, cached once.
- `last_split`: the copy of POMS's Last Split. It is 1 here because recovery
  reset it to 0 and submitted one recovery slice.
- `output_definitions`, `cleanup`, `migration`: what the Stage Wrap-up steps
  read and record; see [cleanup](cleanup.md) and [migration](migration.md).
- `stragglers`, `failure_streaks`: empty once nothing is stalled or failing.
- `switch`: false, turned off by Stage Wrap-up after the migration was verified.

Other campaigns can also hold `max_splits`, `recovery_memory` and
`milestones`. This file also holds an empty `stuck_no_data` section (left out
above) from older code; it is ignored (ADR-0041).

## Troubleshooting

Mail subjects read `[poms_auto_submit] <campaign_name>: <title>: <detail>`.
The modes, exit codes and how many failing Runs each waits for are in
`MODES` in `scripts/core/alert.py` (ADR-0025). A failure is mailed once, on
the Run its streak reaches the threshold (the first failing Run for most,
the third for `POMS unavailable` and `trailing job removal failed`), not on
every Run it repeats; a Run without that failure resets the streak. A Run
that fails one mode twice mails the first subject only; the mail carries the
log of this Run and the one before. A failure before the ini is read
(bad ini, missing module) reaches only the crontab's `cron.out`.

| Symptom | Cause | What to do |
|---|---|---|
| Every Run logs `switch is off` | Stage Wrap-up finished and turned the stage off, or someone set it off. | To run again, set `"switch": true` in `logs/<campaign_name>/state_<ini name>.json` (or delete the key). |
| Runs log `previous run still active (lock held)` | A Run is still going: a long cleanup, or a launch waiting on POMS (up to about 12 minutes per slice). | Wait. If no `poms_auto_submit.py` process for that ini is alive (`ps -fu sbndpro`), the lock is stale: the lock is an `flock`, so it frees itself when the process dies; check that the Run did not hang on something instead. |
| Mail `POMS unavailable` | POMS or the token failed 3 Runs in a row. | Check the token (`source setup.sh` as `sbndpro`) and the POMS web page. The next good Run carries on. |
| `condor_q failed for submission_id=... -- holding every submission in the window` | `condor_q` timed out. | Nothing. That Run counts everything as running, so it submits nothing and starts no wrap-up step; the next Run retries. |
| Mail `POMS launch failed` (`... is LaunchFailed in POMS`) | POMS accepted the launch and then failed it; POMS had already raised its Last Split. | The Run set Last Split back (`set cs_last_split=N`), so the next Run retries the same batch. Read the Submission's launch log in POMS and fix the stage before then, or turn the cron off. |
| Log line `could not set the last split back to N -- split N+1 will be skipped` (in the log tail of the `POMS launch failed` mail) | The set-back after a failed launch failed. | Set the stage's Last Split back to N by hand in POMS; the next Run reads it. |
| Mail `launch not confirmed: proxy error, no new submission after 300s` | The POMS proxy cut the `launch_jobs` call off (HTTP 502) and no new Submission was listed within 300 s (ADR-0044). | Check POMS for a new Submission. If one appeared, nothing to do: the next Run sees it and reads the Last Split from POMS. If none did, the next Run tries again. |
| Mail `launch not confirmed: no jobsub_job_id after 300s` | POMS has not given the Submission a jobsub id. | The Run counted it as launched. Check the Submission in POMS; a Submission with no jobsub id and an active Status holds its slot until POMS settles it. |
| Wrong slice count, or a slice launched from the POMS GUI | — | Nothing to fix in the State File: `last_split` is read from POMS each Run. Correct the Last Split in POMS if it is wrong. |
| `max_splits` in the ini changed but the Run ignores it | The State File holds `max_splits` (set after "no more splits" or by recovery) and wins. | Edit `max_splits` in the State File, or delete the key to use the ini's again. |
| `output definitions: could not infer them -- will retry next run` | SAM error, or the launch command does not name the outputs. | Run `show_output_definitions.py` for the stage and read which step drops the tags. Recovery, cleanup and migration wait until it succeeds, or until you record the definitions by hand (below). |
| Nothing happens, no log line at all | The Run died before logging started. | Read `cron.out` (the crontab's redirect). |

### Recording the Output Definitions by hand

When the inference keeps failing (the `output definitions cannot be inferred`
mail) but you know the stage's Output Definitions (from the job logs), write them into the State
File yourself. A Run that finds the section filled never infers again.

1. Check each definition exists and holds this stage's files:
   `samweb list-definition-files --summary <definition>`.
2. Between two Runs (not while `previous run still active` would show), add the
   section to `logs/<campaign_name>/state_<ini name>.json`. `depth` counts the
   generations below the input file: 1 for a direct child, which is every tier
   in a standard single-stage campaign. Recovery uses only the depth-1 ones.

```json
"output_definitions": [
  {"name": "data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_caf_sbnd", "depth": 1},
  {"name": "data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_flatcaf_sbnd", "depth": 1},
  {"name": "data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_histreco2_sbnd", "depth": 1}
]
```

3. Check the file still parses: `python3 -m json.tool state_<ini name>.json`.
   A section that is not a list of `{name, depth}` entries counts as empty.

A wrong or missing definition here is not caught: recovery, cleanup and the
migration work only on the definitions listed.

Test Launches (`test_launch = 1`) skip all of the above except the launch
itself: no switch, no lock, no Last Split handling. A Test Launch is not set
back after a failed launch.
