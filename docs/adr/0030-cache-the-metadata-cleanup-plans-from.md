# Cache the metadata cleanup plans from

## Context

Planning reads the `process_id`, `parents` and `Dataset.Tag` of every file in
every Output Definition. BNB Respin has three definitions of about 100k files,
and the read took 18.5 minutes in a dry run. A real run replans from scratch (a
dry run records no plan), and a plan has to be remade when files arrive later
(the recovery's, or a manual submission's), so the cost came back every time.

## Decision

`plan_cleanup()` keeps what it read in `<cache_dir>/<stage>_cleanup_metadata_cache.json`
(`{"version": 1, "rows": {file: {process_id, parents, tag}}}`), on dry runs too,
and saves it even when planning fails. The next plan lists the definitions as
before, loads the rows of the files that are still listed, and reads only the
others, then makes the whole plan again from the rows. The grouping and
kept-worker rules are unchanged; only the reads are skipped.

- A file's metadata does not change, so a cached row is as good as a read one.
- A file that is no longer listed (retired) is dropped from the cache, so it is
  never taken for a live one. Ancestors outside the cleaned definitions (the
  inputs) are not cached, so "an ancestor SAM no longer has" is still checked
  against SAM every time.
- Verification after the retirements does not use the cache: it reads SAM again
  on purpose.
- An unreadable or other-version cache is ignored. Delete the file to force a
  full read.

## Consequences

- A second plan costs the listing plus the new files: about a minute for BNB
  Respin instead of 18.5 minutes.
- The cache is about 30 MB for 100k files.
