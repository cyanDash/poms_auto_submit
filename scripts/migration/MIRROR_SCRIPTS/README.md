# MIRROR_SCRIPTS

The scripts that mirror one Output Definition from SBND SAM to SBN SAM, run by
`scripts/migration/run_migration_job.sh`. They were copied on 2026-12-01 from
`/exp/sbnd/app/users/sbndpro/sbnd_to_sbn_mirror`, where they were not under
version control, so that the orchestrator runs these and no longer depends on
that directory.

| File | Origin |
|---|---|
| `SBND2026A_scripts/*.py` | copied unchanged: the SBN mirror scripts (`migrate_sam_definitions.py` is the one in use; `migrate_sam_files_parallel.py` replaces `migrate_sam_files_drop_parents.py`) |
| `refresh_token_loop.sh` | copied unchanged |
| `run_migration.sh`, `env.sh` | new, replace `run_migration_container.sh`: run the job on the host with the pinned samweb client from cvmfs, no container or sbndcode (docs/adr/0038) |
| `migrate_definition.sh` | rewritten: same log lines, the checks around the mirror done on 200 files at a time (docs/adr/0034), and the mirror run by 4 processes (docs/adr/0037) |
| `migrate_sam_files_parallel.py` | new, derived from `migrate_sam_files_drop_parents.py`: batched reads, `--process K/N`, `--dry-run` (docs/adr/0037) |

The original directory is untouched. Change the Python scripts only with their
authors' agreement.
