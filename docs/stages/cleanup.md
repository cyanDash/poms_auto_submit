# Cleanup

The second Stage Wrap-up step (`do_cleanup = 1`): a grid job that is retried
can leave two sets of output files for one input; cleanup retires the extra
ones in SAM. Terms (Output Tier, Kept Worker, ...) are defined in
[CONTEXT.md](../../CONTEXT.md); the design is in ADR-0022, 0030, 0031,
0033, 0036 and 0040.

## Workflow

![Cleanup workflow](img/cleanup.svg)

**When it starts.** At the Stage Wrap-up gate (no splits left, a Submission
history, nothing running per `condor_q`; see [recovery](recovery.md#workflow)),
once recovery is handled or `do_recovery` is off. It never runs on a Test
Launch.

**Before it starts.** Once the Output Definitions are recorded, every Run
reads the metadata of the files they gained since the last Run into a cache
(the hourly prefetch, silent unless it fails), so the plan finds most of it
already read.

**What it does**, under the Run's lock:

1. **Plan.** It reads the recorded Output Definitions (it never infers them).
   For each input it picks one Kept Worker and keeps that job's files in
   every Output Tier; the input's files from any other job are marked for
   retirement. If a deeper tier was written by other jobs (chained stages),
   one whole chain is kept. The plan goes to
   `logs/<campaign_name>/cleanup/cleanup_plan_<ini name>.json`, and the State
   File's `cleanup` section records it:
   `{"plan_path": "...", "done": [], "finished": false}`.
2. **Retire**, one definition at a time, deepest first, then within a depth
   in the order `flatcaf`, `caf`, `histreco2`, `larcvreco1`, `reco1`. Before a
   definition's first file is retired, the full paths of its marked files go
   to `logs/<campaign_name>/cleanup/<definition>_retired_files.txt`.
3. **Verify** each definition before the next starts: each input has only its
   kept files live, with live parents. A verified definition is added to
   `done`.
4. **Finish.** When all are verified, `finished` becomes true and the log
   says `cleanup: done and verified`. The [migration](migration.md) starts in
   the same Run; without `do_migration` the switch turns off and the
   "everything done" mail goes out.

Things to know:

- **Nothing is deleted.** Files are only retired in SAM. No location is
  removed and no file is deleted from disk. Delete them yourself later,
  using `<definition>_retired_files.txt` as the list.
- **Keep `<definition>_retired_files.txt`.** It is the only record of what
  was retired. SAM cannot list a retired file, not even with
  `availability: retired` (see `docs/poms_client_gotchas.md`).
- **A retirement cannot be undone with a SAM query.** To put files back,
  declare them again from the paths in `<definition>_retired_files.txt` with
  fife_utils' `sam_add_dataset`. This has not been tried yet; test it on a few
  files first.
- **A file with live children outside the plan is left in place** (another
  campaign used it as input). The log says `N file(s) left in place, they
  have children outside the plan`. It does not block the finish.
- **Files under an already retired file of this stage are retired too.** A
  parent SAM no longer has is taken as one of this stage's retired files only
  when it sits at the depth of a cleaned definition; the plan lists the files
  under it by the retired file's name. A missing parent at any other depth
  stops the cleanup (`ungrouped`).
- **A big campaign takes long.** The first plan reads the metadata of every
  output file (1000 files a SAM call), then retires files one by one. Hourly
  Runs that start meanwhile skip with `previous run still active`.

### What you see in the log

The campaign log gets the summary: `cleanup: started for N definition(s)`,
progress of the metadata read, `cleanup: plan written`, one total line per
definition, and the result. The per-file lines (`retired ...`, `left in place
...`, verification failures per input) go to
`logs/<campaign_name>/cleanup/<campaign_stage_name>_cleanup.log` (appended
to; a dry run's lines are marked `[dry run]`). The last lines of the Run
point there: `The retired file paths and cleanup logs are listed in
$LOGS/cleanup/`.

The Run that finished the cleanup of
`SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full` (2026-12-01; most of the
metadata had been prefetched in earlier Runs, the per-definition re-reads are
cut to `...`, and the migration lines that followed are left out). Each
definition had 4 duplicates:

```
2026-12-01 13:11:00,680 INFO ===== poms_auto_submit run start =====
2026-12-01 13:11:00,780 INFO Starting new HTTPS connection (1): pomsgpvm02.fnal.gov
2026-12-01 13:12:36,281 INFO decision: skip (max_splits reached: last_split=1 max_splits=1)
2026-12-01 13:12:40,202 INFO recovery: already handled (set recovery_handled to false in configs/../logs/SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full/state_Gen2_Run1_BNBLight_Data_Respin_Full.json to re-evaluate)
2026-12-01 13:12:40,314 INFO cleanup: started for 3 definition(s) -- detailed log in configs/../logs/SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full/reco2_caf_cleanup.log
2026-12-01 13:12:40,590 INFO Starting new HTTPS connection (1): samsbnd.fnal.gov
2026-12-01 13:12:41,963 INFO cleanup: data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_flatcaf_sbnd: 100870 file(s) listed
2026-12-01 13:12:43,167 INFO cleanup: data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_caf_sbnd: 100870 file(s) listed
2026-12-01 13:12:44,371 INFO cleanup: data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_histreco2_sbnd: 100870 file(s) listed
2026-12-01 13:12:45,399 INFO cleanup: metadata of 262740 of 302610 file(s) came from the cache
2026-12-01 13:13:08,738 INFO cleanup: read metadata of 10000 of 39870 file(s)
2026-12-01 13:13:30,278 INFO cleanup: read metadata of 20000 of 39870 file(s)
2026-12-01 13:13:52,270 INFO cleanup: read metadata of 30000 of 39870 file(s)
2026-12-01 13:14:13,586 INFO cleanup: read metadata of 39870 of 39870 file(s)
2026-12-01 13:14:19,663 INFO cleanup: plan written to configs/../logs/SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full/cleanup_plan_Gen2_Run1_BNBLight_Data_Respin_Full.json
2026-12-01 13:14:20,951 INFO cleanup: data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_flatcaf_sbnd: 100870 file(s), 100866 kept, 4 retired, 0 left in place
...
2026-12-01 13:25:50,791 INFO cleanup: data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_caf_sbnd: 100870 file(s), 100866 kept, 4 retired, 0 left in place
...
2026-12-01 13:37:32,005 INFO cleanup: data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_histreco2_sbnd: 100870 file(s), 100866 kept, 4 retired, 0 left in place
...
2026-12-01 13:49:05,237 INFO cleanup: verified 100866 input(s)
2026-12-01 13:49:05,372 INFO cleanup: full paths of the files to retire are listed in configs/../logs/SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full/data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_flatcaf_sbnd_retired_files.txt, configs/../logs/SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full/data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_caf_sbnd_retired_files.txt, configs/../logs/SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full/data_SBND2026A_Gen2_Run1_BNBLight_Data_Respin_Full_v10_14_02_10_histreco2_sbnd_retired_files.txt
2026-12-01 13:49:05,372 INFO cleanup: done and verified -- switch stays on for the SBN migration
2026-12-01 13:49:31,179 INFO ===== poms_auto_submit run end =====
```

Today's code differs in three lines: it no longer logs `recovery: already
handled`, the paths go only to the last lines of the Run (ADR-0036), and the
last cleanup line is `cleanup: done and verified`.


### Review with a dry run

Run `./scripts/poms_auto_submit.py -c configs/<ini> --dry-run` when cleanup
is due. It writes the plan and the `<definition>_retired_files.txt` lists and
retires nothing. Check that `fallback_used` is `false` and that the `retired`
lists look right. A dry run records nothing in the State File, so it needs
the Output Definitions already recorded by a real Run.

## Troubleshooting

| Symptom | Cause | What to do |
|---|---|---|
| `cleanup: no output definitions recorded -- switch stays on, will retry next run` | Inference has not succeeded. | See the inference row in [submission troubleshooting](submission.md#troubleshooting). |
| `cleanup: SAM dropped the connection (...) -- retry in N s` | SAM closed the TLS connection during the metadata read. | Nothing: it retries after 5 s and 30 s. The cache is saved every 10,000 files. |
| Mail `cleanup failed: SSL error ...` or `SAM error: metadata prefetch ...` | A third drop in a row. | Nothing; the next Run resumes from the cache with a fresh retry budget. If it repeats every Run, check SAM's status. |
| `cleanup: ... ungrouped` | A file could not be placed under an input (no metadata, no parent, or a wrong depth in `output_definitions`). Nothing was retired. | Read the files the error names. Fix their metadata or the `output_definitions` section, then delete the `cleanup` section so the next Run plans afresh. |
| Mail `cleanup failed: verification failed for N input(s)` | After retiring, some inputs still have the wrong files live; often a file appeared after the plan was made. | The per-input reasons are in the cleanup log. Delete the `cleanup` section to plan afresh. |
| `the unfinished plan ... is for <A>, not <B>` | The recorded Output Definitions changed after the plan was made. | Delete the `cleanup` section. |
| `cleanup: no Output Tier known for <definition>, cleaned after the known tiers` | The definition's name does not end `_<tier>_sbnd` for a known tier. | Check the order is right for this stage; it is a warning, not a failure. |
| Cleanup should run again on a finished stage | `cleanup.finished` is true and the switch is off. | Delete the `cleanup` section and set `"switch": true`. The `*_retired_files.txt` lists are added to, not replaced. |

Restarting a cleanup from scratch is always: **delete the `cleanup` section of
`logs/<campaign_name>/state_<ini name>.json`.** The next Run makes a new plan.
Already retired files stay retired, and the new plan sees only live files.

A campaign that was mid-cleanup before the files moved to `cleanup/`
(ADR-0036) keeps its saved plan; its new retired-file lists and cache start
in `cleanup/`.
