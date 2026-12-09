# SBN migration

The last Stage Wrap-up step (`do_migration = 1`): mirror each Output
Definition from SBND SAM to SBN SAM, one detached job per definition on its
own GPVM. Terms are defined in [CONTEXT.md](../../CONTEXT.md); the design is
in ADR-0027, 0032, 0034, 0037, 0038 and 0040.

## Setup, once per cron host

- **The cron host's principal must be in sbndpro's `~/.k5login`.** The jobs
  start over SSH with a Kerberos ticket from sbndpro's keytab, which the
  other GPVMs accept only for a principal listed there, e.g.
  `sbndpro/cron/sbndgpvm03.fnal.gov@FNAL.GOV`. All of sbndgpvm01-07 are
  listed, so the cron can run on any of them.
- **Test from cron as `sbndpro` before first use.** Add a one-off line, read
  the newest `logs/migration_cron_probe_*.log`, then remove the line. The
  probe starts no screen and no migration, and changes nothing in SAM.

```cron
<min> <hour> <day> <month> * /bin/bash /exp/sbnd/app/users/sbndpro/mcp/sdas1/poms_auto_submit/scripts/migration/migration_cron_probe.sh
```

## Workflow

![Migration workflow](img/migration.svg)

**When it starts.** At the Stage Wrap-up gate (no splits left, a Submission
history, nothing running per `condor_q`; see [recovery](recovery.md#workflow)),
once recovery is handled and cleanup is finished (each only when it is on).
After a cleanup finishes, the migration starts in the same Run.

**What each Run does:**

1. **Polls the started jobs.** A job's log is
   `logs/<campaign_name>/migration/<definition>.log`; while it runs the
   campaign log says `migration: <definition>: still running on <host> (42.3%,
   42,677 of 100,866 files)`.
2. **Verifies the finished ones.** When the job log has its `Finished ...
   exit=N` line, the definition is `done` only if the exit code is 0, the log
   has `Done Mirroring Dataset!!!!` and no file errors, and SBND and SBN count
   the same files: `migration: <definition>: verified, N file(s) in SBN`.
   Anything else is `failed`.
3. **Starts the rest.** A definition with any file only on scratch is held,
   because the mirror script skips scratch locations; it starts once the
   files are in persistent. The others go to the three least-loaded idle
   GPVMs (15-minute load from `uptime`), never the cron host: the Run mints
   the production token on the machine, then starts `screen -dmS sbnmig_<hash>`
   running `scripts/migration/run_migration_job.sh`. The job claims the
   definition with a symlink `<definition>.log.claim` naming its host, then
   mirrors with 4 processes (`MIRROR_SCRIPTS/migrate_definition.sh`).
4. **Finishes.** When every definition is `done`: `migration: all N
   definition(s) verified`, the switch turns off and the "everything done"
   mail goes out.

The State File's `migration` section holds one record per definition:
`{host, session, log, status}`, status `running`, `done`, `failed` or
`not_started`. A started definition is never relaunched by the script.

A dry run only reads: it logs which definitions it would start.

The last lines of a Run that touched the migration point at the job logs:
`The migration logs can be found in $LOGS/migration/`.

### What you see in the log

From `SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full`. An hourly Run while the
three jobs ran (that code did not print the percentage yet):

```
2026-12-02 00:04:21,377 INFO migration: data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_caf_sbnd: still running on sbndgpvm04.fnal.gov
2026-12-02 00:07:04,431 INFO migration: data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_flatcaf_sbnd: still running on sbndgpvm07.fnal.gov
2026-12-02 00:09:49,808 INFO migration: data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_histreco2_sbnd: still running on sbndgpvm03.fnal.gov
2026-12-02 00:09:51,316 INFO migration: machines by 15-minute load: sbndgpvm05.fnal.gov 2.83, sbndgpvm02.fnal.gov 5.61, sbndgpvm06.fnal.gov 7.09
```

The Run that verified them and turned the stage off:

```
2026-12-02 01:00:09,153 INFO ===== poms_auto_submit run start =====
2026-12-02 01:00:09,411 INFO Starting new HTTPS connection (1): pomsgpvm02.fnal.gov
2026-12-02 01:01:47,750 INFO decision: skip (max_splits reached: last_split=1 max_splits=1)
2026-12-02 01:01:50,346 INFO recovery: already handled (set recovery_handled to false in configs/../logs/SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full/state_Gen2_Run1_BNBLight_Data_Respin_Full.json to re-evaluate)
2026-12-02 01:01:53,278 INFO Starting new HTTPS connection (1): samsbnd.fnal.gov
2026-12-02 01:01:53,789 INFO Starting new HTTPS connection (1): samsbn.fnal.gov
2026-12-02 01:01:54,327 INFO migration: data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_caf_sbnd: verified, 100866 file(s) in SBN
2026-12-02 01:01:57,240 INFO migration: data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_flatcaf_sbnd: verified, 100866 file(s) in SBN
2026-12-02 01:02:00,483 INFO migration: data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_histreco2_sbnd: verified, 100866 file(s) in SBN
2026-12-02 01:02:03,465 INFO migration: machines by 15-minute load: sbndgpvm04.fnal.gov 0.82, sbndgpvm03.fnal.gov 1.36, sbndgpvm07.fnal.gov 2.27, sbndgpvm05.fnal.gov 2.30, sbndgpvm02.fnal.gov 4.40, sbndgpvm06.fnal.gov 7.63
2026-12-02 01:02:03,512 INFO migration: all 3 definition(s) verified -- everything is done
2026-12-02 01:02:03,572 INFO migration: all 3 definition(s) verified -- switch turned off
2026-12-02 01:02:03,583 INFO ===== poms_auto_submit run end =====
```

Today's code logs no `recovery: already handled`, and ends with `wrap-up:
migration verified -- everything is done` and `wrap-up: switch turned off`.

The end of a job log, `migration/<definition>.log` (the per-file lines cut to
`...`):

```
Checking SBND and SBN DB before mirroring
Done checking DB before mirroring
Checking sbn.migrate before mirroring
Done checking sbn.migrate before mirroring
Migrate_sam_files
...

100866 files queried.
100866 files declared.
0 files modified.
100866 locations added.
100866 files migrated.
Done
Done checking DB after mirroring
Done checking sbn.migrate after mirroring
Migrate_sam_definition
1 definitions in source database.
27399 definitions in target database.
1 definitions needing to be migrated.

Checking definition data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_caf_sbnd
Adding definition data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_caf_sbnd

1 definitions in source database.
1 definitions migrated.
0 definitions skipped.
27400 definitions in target database.
Done
Done Mirroring Dataset!!!!
SBND:
File count:	100866
Total size:	791435953477
Event count:	4795742
SBN:
File count:	100866
Total size:	791435953477
Event count:	4795742
Finished Wed Dec  2 00:10:57 CST 2026 exit=0
```

### Result so far

The first full run, `SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full`, mirrored
3 definitions of 100,866 files each on sbndgpvm03, 04 and 07; all were
verified on 2026-12-02 at 01:02 and the switch turned off. That run used the
single-process mirror (about 250 files a minute per job); the 4-process
mirror (ADR-0037) came after.

## Troubleshooting

| Symptom | Cause | What to do |
|---|---|---|
| Mail `SBN migration waiting: <definition>: N of M file(s) only on scratch` (after 24 Runs) | Some files are only on `/pnfs/sbnd/scratch`. | Move the files to `/pnfs/sbnd/persistent` (clone, validate, then remove the scratch copies). It starts on the next Run after. |
| `migration: no machine answered the load check -- nothing started` | SSH to every GPVM failed. | Check that the cron host's principal (`sbndpro/cron/<host>@FNAL.GOV`) is in sbndpro's `~/.k5login`; run the cron probe. |
| `migration: could not read the load of <host> -- not used` | That GPVM did not answer. | Nothing; another machine is used. |
| `migration: <definition>: never started on <host> -- will use another machine`, every Run, empty `migration/` folder | The job dies before claiming: the token mint failed (see `<definition>.log.token`) or the job script cannot run. | Read `<definition>.log.token`. Run the job script by hand on that host as `sbndpro` to see the error. |
| Mail `SBN migration failed: no Kerberos ticket` | sbndpro's keytab gave no ticket. | Check `~/<uid>.keytab` with `klist -k`. |
| Mail `SBN migration failed: <definition>: job on <host> ended without finishing` | The screen is gone and the log has no `Finished` line: the job was killed, the host rebooted, or a leftover `.claim` made a new job exit at once. | Restart the definition (below). |
| Mail `SBN migration failed: <definition>: job log is not clean` | The job finished with a non-zero exit, without `Done Mirroring Dataset!!!!`, or with `File not mirrored` / `sbn.migrate field error` lines. | Read the job log. Then restart the definition (below); the rerun resumes. |
| Mail `SBN migration failed: <definition>: N file(s) in SBND, M in SBN` | The counts differ after a clean log. | Compare the two definitions with `samweb -e sbnd/sbn list-definition-files`; restart if files are missing. |
| `migration: <definition> FAILED, log ... -- needs a person; it is never relaunched, switch stays on`, every Run | The definition stays `failed` until a person resets it. Only the first failing Run mails (with the cause above); later Runs stay silent while the streak lasts. | Restart the definition (below). |
| `migration: <definition>: SAM check failed (...) -- will retry next run` | SAM did not answer the count. | Nothing; the next Run verifies again. |

Jobs that never started, from the same campaign (2026-12-01, before the fix
for a relative log path passed over SSH): every Run found no `.claim` and
moved each definition to another machine.

```
2026-12-01 14:01:49,666 INFO migration: data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_caf_sbnd: never started on sbndgpvm01.fnal.gov -- will use another machine
2026-12-01 14:01:49,666 INFO migration: data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_flatcaf_sbnd: never started on sbndgpvm02.fnal.gov -- will use another machine
2026-12-01 14:01:49,667 INFO migration: data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_histreco2_sbnd: never started on sbndgpvm03.fnal.gov -- will use another machine
2026-12-01 14:01:49,695 INFO Starting new HTTPS connection (1): samsbnd.fnal.gov
2026-12-01 14:01:59,891 INFO migration: data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_caf_sbnd: started on sbndgpvm02.fnal.gov, log configs/../logs/SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full/migration/data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_caf_sbnd.log
2026-12-01 14:02:00,571 INFO migration: data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_flatcaf_sbnd: started on sbndgpvm03.fnal.gov, log configs/../logs/SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full/migration/data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_flatcaf_sbnd.log
2026-12-01 14:02:01,865 INFO migration: data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_histreco2_sbnd: started on sbndgpvm04.fnal.gov, log configs/../logs/SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full/migration/data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_histreco2_sbnd.log
```

### Stopping and restarting a definition

The script never relaunches a `failed` definition, and it marks a `running`
one `failed` as soon as it finds no live screen and no `Finished` line. To
stop a job started with the wrong code, or to rerun a failed one, do all of
this **before the next cron Run**:

1. On the host the `.claim` names, stop the job: `screen -S sbnmig_<hash> -X
   quit` (the session is in the State File record), then kill any
   `migrate_sam_files_parallel.py` and `refresh_token_loop.sh` processes
   left behind.
2. Delete `logs/<campaign_name>/migration/<definition>.log.claim`. A leftover
   claim makes the next job exit at once.
3. Delete that definition's record from the `migration` section of
   `logs/<campaign_name>/state_<ini name>.json` (or the whole section when
   restarting every definition).

The next Run starts the definition on a free machine. The rerun resumes:
the mirror takes only files not yet flagged `sbn.migrate 0`, and up to 400
files a stopped job left in SBN unflagged are completed.

The checks before the mirror stop a rerun (exit 1, `job log is not clean`) in
three cases a stopped job cannot have caused:

- `File flagged migrated but not in SBN`;
- `sbn.migrate is 1 or 2 for file`;
- more than 400 files `already exists in SBN` without a flag.

These need SBN-side cleanup that the mirror scripts' authors should advise;
there is no procedure for it here.

### Do not change scripts under a running job

The jobs read `scripts/migration/` from the checkout the cron runs from, and
bash reads a script as it goes. Do not `git pull` into the production
checkout, or edit the mirror scripts, while a migration job runs. The Python
mirror scripts in `MIRROR_SCRIPTS/SBND2026A_scripts/` belong to other authors;
change them only with their agreement.
