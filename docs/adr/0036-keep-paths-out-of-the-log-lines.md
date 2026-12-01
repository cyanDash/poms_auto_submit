# Keep paths out of the log lines

## Context

Log lines named files by path: `recovery: already handled (set recovery_handled
to false in configs/../logs/<campaign>/state_<ini>.json ...)`, the cleanup plan
and log, the retired-file lists, and (on `sbn-migration`) each migration log.
The paths were long, and relative ones (`configs/../logs/...`) read oddly.
Cleanup also put its log, plan, metadata cache and retired-file lists beside
the run's own log.

## Decision

- `load_config()` makes the campaign's log directory absolute.
- The lines about recovery, cleanup and migration name no path (`recovery:
  already handled`, `cleanup: plan written`, `migration: <definition>: started on
  <host>`). A run that did cleanup (or migration) ends, just before the
  `run end` line, with
  `LOGS=<campaign log directory>/` and `The retired file paths and cleanup logs
  are listed in $LOGS/cleanup/` (`The migration logs can be found in
  $LOGS/migration/`).
- Everything cleanup writes goes in `$LOGS/cleanup/`: its log, the plan file, the
  metadata cache and `<definition>_retired_files.txt`.

## Consequences

- A cleanup half-done under the old layout keeps its saved plan (the State File
  holds its path) but starts a new retired-file list and metadata cache in
  `cleanup/`; move the old files there first to keep one record.
- How to re-evaluate a handled recovery (edit `recovery_handled` in the State
  File) is no longer in the log; it belongs in a troubleshooting section of the
  README.
