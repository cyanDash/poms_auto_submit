# Retry a dropped SAM connection and checkpoint the metadata cache

## Context

Two real cleanup runs of BNB Respin (2026-12-01, 11:42 and 13:00) died in the
bulk metadata read with `SAMWebSSLError: TLS/SSL connection has been closed
(EOF)`, 37 and 58 minutes into the run. `samweb_client` retries a timeout or a
refused connection itself (exponential wait, up to 6 hours) but raises an SSL
drop at once, so one dropped connection ended planning. The metadata cache
(ADR-0030) was saved only when planning ended, so a run killed without
unwinding (SIGKILL, node reboot) would have lost all it had read.

## Decision

- `_fetch_metadata()` reads each batch through `_read_batch()`: on a
  `SAMWebConnectionError` (its subclass `SAMWebSSLError` included, matched by
  class name in `sam_client.is_connection_error()`) it waits 5 s, then 30 s,
  and asks for the same batch again; the third drop is raised as before. Any
  other error is raised at once. Each retry logs a WARNING. Verification reads
  through the same function, so it gets the same retry.
- A bulk read is 1000 files (was 500), with no pause between calls
  (`METADATA_PAUSE_SECONDS = 0`; set it above 0 to space them out). A SAM
  colleague advised 10,000 per call with a pause (parallel clients would hit
  the same backend and not help), but SAM answers a call of more than 1000 files
  with `SAMWebBadRequest: Too many files requested (max 1000)` (measured
  2026-12-01 with 100,000 files in one call), so 1000 is the ceiling. Reading
  100,000 files took 221 s in 500-file calls (1.11 s per call) and 212 s in
  1000-file calls (2.12 s per call), neither with a drop. A 5 s pause per call
  would add about 25 minutes to a cold 300k read, so it is off; the retry
  covers a drop.
- Planning saves the cache every `CACHE_SAVE_EVERY_FILES` (10,000) files read,
  as well as when it ends.

## Consequences

- A single drop costs one repeated batch (1000 files) and the wait, not the run.
- A cold 300k read takes about 11 minutes.
- Saving rewrites the whole cache (about 80 MB at 300k files); a cold plan of
  300k files saves about 30 times.
- A retry does not resume a verification across runs: verification still
  reads every kept file again (ADR-0030).
- Not changed: `samweb_client`'s socket timeout is one hour, so a hung call can
  still stall a batch for a long time before the library retries it.
