# Stage Wrap-up owns the order, the gates and the switch

## Context

What happens once a Campaign Stage has no splits left was spread over four
places: `run()` reached recovery by two paths (our count reaching
`max_splits`, and POMS answering "no more splits"), the Campaign Snapshot
held `recovery_ready`, `cleanup_ready` and `migration_ready`, which repeated
each other's `do_*` and State File checks, and both cleanup and the SBN
Migration turned the switch off, cleanup only after checking `do_migration`.
Three recent changes (24b76c9, 1584d58, 9edac8e) each had to touch several
of these.

## Decision

- **One module, `scripts/jobs/stage_wrap_up.py`.** `advance(cfg, session,
  snapshot, dry_run)` runs the enabled steps in order: recovery, cleanup,
  SBN Migration, then the switch off with the one "everything done" mail.
  Each step answers "finished?" from its own State File marker
  (`recovery.is_handled`, `cleanup.is_finished`, `migration.is_finished`);
  no new section. Cleanup and migration no longer touch the switch.
  Recovery alone never turns the switch off, as before.
- **One gate for every step: nothing running at all** (`any_still_running()`
  with no threshold) and a Submission history. The history is only required
  until a step has started (recovery handled, or a `cleanup` or `migration`
  section): the window holds only the last 72h (plus anything POMS-active), and a
  step that started before it emptied must not stop. This replaces ADR-0016's 98%
  for cleanup and migration, so no step starts while jobs still write
  outputs. A run that does recovery stops there; a verified cleanup lets the
  migration start in the same run.
- **POMS's "no more splits" is final.** `run()` sets `max_splits =
  last_split` in the State File, so the stage counts as having no splits
  left from then on, reaches Stage Wrap-up the same way as when our count
  runs out, and the Straggler check (ADR-0039) runs for it too.
- **Recovery commits at the dataset switch.** The memory is raised before
  the switch and recorded in the State File (`recovery_memory`), so a retry
  never raises it twice; recovery is marked handled right after the switch.
  A failure before the switch (memory, switch) is a `recovery_failed` and the
  next run retries everything; a failure after it leaves the ordinary next
  runs to submit the recovery slices, and recovery never runs a second time
  on its own Recovery Dataset.
- The Campaign Snapshot keeps only in-flight questions; it lost the three
  `*_ready` methods and gained `has_submissions()`.

## Consequences

- A stalled Submission blocks cleanup until it finishes, fails or is
  removed. With 50 or fewer unfinished jobs the operator gets the "no job
  progress" mail (ADR-0039); a stall of more jobs sends nothing.
- A DAG whose last jobs all failed reads as `Completed` and lets cleanup
  start; those inputs have no outputs. Accepted.
- Dry runs are unchanged: no recovery, the cleanup plan is written, the
  migration only reads, the switch is never written.
