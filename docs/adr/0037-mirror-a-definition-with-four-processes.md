# Mirror a definition with four processes

## Context

`migrate_sam_files_drop_parents.py` mirrors one file at a time, about 6 SAM
calls each, and ran at about 250 files a minute: ~7 hours for a 100,866-file
definition. Timed on the SBND test dataset with the production token
(2026-12-01), per file: SBN `declareFile` 59 ms, SBND `getMetadata` 49 ms,
SBN `getMetadata` 29 ms, `addFileLocation` 25 ms, the two `locateFile` 12-15 ms
each, flagging `sbn.migrate` 14 ms. The four reads were half the time and the
writes the other half. SAM has a batch read (`getMultipleMetadata` with
locations: about 3 ms a file) but no batch declare or add-location.

## Decision

`MIRROR_SCRIPTS/migrate_sam_files_parallel.py` replaces it in
`migrate_definition.sh`. It reads 100 files' metadata and locations from SBND
and SBN in one call each, keeps the same cleanup, checks, log lines and
`sbn.migrate` flag, and flags a chunk in one call. `migrate_definition.sh`
starts `MIGRATE_PROCESSES` copies (default and maximum 4, the GPVMs being
shared), each taking the files whose name hashes (`crc32 % N`) to its number K,
and fails the job if any process exits non-zero. A process skips a file that
fails (logged "Unable to migrate file") and exits 1; the post-checks still name
it. the mirror script only takes files not yet flagged, so a rerun resumes.

The checks before the mirror used to stop the job at the first file already in
SBN or with `sbn.migrate` set. That guarded a backlog of old datasets, some
migrated by other people, whose SBN metadata the mirror would have overwritten.
Our datasets are new, so a file in SBN is our own leftover. The checks now stop
only for what a stopped job cannot have left: a file flagged 0 but missing from
SBN (the mirror would never redo it), a flag of 1 or 2 (a person must look), or
more than 400 files (4 processes x a 100-file chunk) in SBN without a flag.
Fewer than that are reported and completed.

Measured on 200 files each: old script 4.6 files/s, one process 9.0, four 18,
eight 23.6 (start-up weighs on these small runs). A full run through
`migrate_definition.sh` with 4 processes mirrored 1,000 files in 53 s, checks
and definition included.

The hourly run's "still running" line now shows the percentage: files flagged in
the job log over the lines of the definition's `.list`.

## Consequences

- The Python mirror scripts in the old directory are untouched; the original
  `migrate_sam_files_drop_parents.py` stays in `MIRROR_SCRIPTS` unused.
- Processes cannot share one host's SAM write limit beyond what SAM allows;
  more than 4 per job needs this ADR revisited.
- `MIGRATE_INCLUDE_SCRATCH=1` copies scratch locations; tests only.
- `scripts/migration/bench_sam_calls.py` times each SAM call.
