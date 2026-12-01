# MIRROR_SCRIPTS

The scripts that mirror one Output Definition from SBND SAM to SBN SAM, run by
`scripts/migration/run_migration_job.sh`. They were copied on 2026-12-01 from
`/exp/sbnd/app/users/sbndpro/sbnd_to_sbn_mirror`, where they were not under
version control, so that the orchestrator runs these and no longer depends on
that directory.

| File | Origin |
|---|---|
| `SBND2026A_scripts/*.py` | copied unchanged: the SBN mirror scripts (`migrate_sam_files_drop_parents.py` is the one in use) |
| `refresh_token_loop.sh` | copied unchanged |
| `run_migration_container.sh` | copied; runs the scripts next to itself and works in the log's directory instead of the mirror directory |
| `migrate_definition.sh` | rewritten: same two Python calls and log lines, with the checks around them done on 200 files at a time (docs/adr/0034) |

The original directory is untouched. Change the Python scripts only with their
authors' agreement.
