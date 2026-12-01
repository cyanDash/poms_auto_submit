# Check a definition in batches around the mirror

## Context

`migrate_definition.sh` (in the mirror directory, not in this repo) checked each
file before and after mirroring with samweb command-line calls: before, a count
in SBND (never used), a count in SBN and `get-metadata` for `sbn.migrate`; after,
the same again. That is 6 calls per file, 0.385 s a file measured on 200 files
(2026-12-01), so about 10.5 hours for a 100k-file definition before the mirror
scripts start.

## Decision

`scripts/MIRROR_SCRIPTS/migrate_definition.sh` replaces those loops with queries on 200 files
(or on the whole definition) and runs the same two mirror scripts. It prints the
lines `migration.py` reads from the log, unchanged:

| Check | Before (per file) | Now |
|---|---|---|
| Not in SBN yet | `sbn count-files "file_name F"` | `sbn list-files "file_name F1,F2,..."`, 200 names a call |
| `sbn.migrate` unset | `get-metadata` and `jq` | `sbnd list-files "defname: D and sbn.migrate 0,1,2"`, one call |
| Mirrored once | two `count-files` | the same `list-files` by name, missing ones named |
| `sbn.migrate` is 0 | `get-metadata` and `jq` | `sbnd list-files "defname: D minus sbn.migrate 0"`, one call |

A check names at most 50 files and counts the rest. A file that was already in
SBN or has `sbn.migrate` set still stops the job (exit 1) before any mirroring.
`MIRROR_DIR` points at the mirror directory (default as in
`run_migration_job.sh`).

Measured on SBND2026A BNB Respin flatcaf (100,866 files, nothing migrated):
the two pre-checks took 73.5 s in all. On 10,000 files the old per-file calls
and the new queries gave the same answers for 200 migrated files (all in SBN, all
flagged) and the new ones found nothing for the rest, as expected.

The mirror scripts were not under version control and the wrapper is not ours
to overwrite, so they are copied into `scripts/MIRROR_SCRIPTS/` (README there
lists what each file is and what was changed) and `run_migration_job.sh` runs
those; the original mirror directory is left as it was. The Python scripts and
`refresh_token_loop.sh` are copies; `run_migration_container.sh` runs the
scripts beside itself and works in the log's directory (the `.list` files
land there) instead of the mirror directory. `MIRROR_DIR` still overrides the
directory.

## Consequences

- Nothing in the mirror directory is changed or needed.
- The two mirror Python scripts are untouched: they still read and write one
  file at a time (about 7 SAM calls a file). Reading with `getMultipleMetadata`
  in batches there is the next saving.
