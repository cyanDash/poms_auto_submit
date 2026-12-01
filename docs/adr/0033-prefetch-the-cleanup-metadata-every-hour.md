# Prefetch the cleanup metadata every hour

## Context

Cleanup plans from the metadata of every output file, about 300k for BNB Respin,
and reads what the cache (ADR-0030) lacks. Read cold, that is about 11 minutes
of continuous SAM calls, and in 2026-12-01 two such runs died of a SAM
connection drop 37 and 58 minutes in (ADR-0031). The outputs arrive over the
whole campaign, about a hundred files an hour, so reading them as they appear
asks SAM for little at a time.

## Decision

- Every run, when `do_cleanup` is on, the Output Definitions are recorded, no
  cleanup plan exists yet and it is not a dry run, `cleanup.prefetch()` lists the
  definitions and reads the metadata of the files the cache lacks
  (`duplicate_cleanup.prefetch_metadata()`: the same reads, retry and
  10,000-file checkpoints as planning). Nothing is changed in SAM.
- The Output Definitions are inferred as soon as a Submission that is not a
  test one (subgroup other than `test`) is at least 50% done by `condor_q`
  (`CampaignSnapshot.output_expected()`), not only when no splits are left. Such
  an early try is silent: it logs nothing when it fails (the outputs may not be
  there yet), and one line when it records the definitions. The try once no
  splits are left still reports a failure as before.
- The hourly run logs nothing about this unless the prefetch fails: its lines go
  to the cleanup log only, and a failure is logged as an ERROR with the SAM
  error (or crash) mode, which mails (ADR-0025). The next run starts the prefetch
  again with a full retry budget; the cache keeps what was read.

## Consequences

- By the time cleanup is ready its plan finds nearly everything cached, so it
  reads little and a SAM drop has little to interrupt.
- The recorded definitions can be incomplete if a tier writes its first file
  after the stage passes half way: they are recorded once and not inferred
  again. Set `do_cleanup` only for stages whose definitions all appear early.
- Each hour loads and saves the cache file (about 80 MB at 300k files), a few
  seconds.
- Verification now reads only the definition it verifies, not every kept file of
  every definition, so it costs a third of what it did.
