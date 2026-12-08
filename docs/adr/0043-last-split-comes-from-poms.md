# The last split comes from POMS

## Context

ADR-0042 gave `last_split` one writer, but the count was still the script's
own: it started from the State File (or an old ini's `last_split`) and went
up by one per launch. POMS keeps its own count, the stage's `cs_last_split`
(`None` before the first launch, then 1, 2, ...), and that is the one that
decides which batch the next `launch_jobs` gets. The two drift whenever
someone launches from the POMS GUI, and an operator correcting the count had
to edit the State File.

POMS raises `cs_last_split` on a launch that ends `LaunchFailed` too (the
operator's experience). ADR-0026 kept such a launch uncounted so the next run
retries it, but POMS's count had already moved on, so the retry would get the
next batch and the failed one would never run.

## Decision

- `cs_last_split` is the count. Each run reads it first
  (`splits_accounting.sync`, `None` read as 0); a failed read skips the run
  like a failed progress fetch (`poms_unavailable`). It is read again before
  each launch.
- After a `LaunchFailed`, the script sets `cs_last_split` back to the value
  read before that launch (`PomsSession.set_last_split`, the same
  `update_campaign_stage` call recovery uses), so the next run retries the
  same batch. If that write fails, the failure is logged as `launch_failed`
  naming the split that will be skipped, and the count follows POMS.
- The State File keeps `last_split` as a copy of the last value read; nothing
  decides from it across runs. The ini's `last_split` is no longer read.
- Test Launches use POMS's separate `last_split_test` and are untouched.

A launch from the POMS GUI between the read and the set-back would be undone
by it. The window is seconds, and the operator judged the risk very low.

## Consequences

- GUI launches and recovery's reset are counted without anyone editing the
  State File.
- `cs_last_split` can be set to 0 but not back to `None`
  (`docs/poms_client_gotchas.md`); POMS treats the two alike.
- Every run makes one more `show_campaign_stages` call, plus one per slice
  launched.

## Confirmed live (2026-12-07)

A real launch on `reco2_caf` (27304) with `-Oglobal.sam_dataset` blank:
502 at 5:00, Submission 3190983 found at 7:10 (ADR-0044), `LaunchFailed`
10 s later, `set cs_last_split=0`; POMS read back 0 afterwards. Raw output:
`docs/raw/launch_failed_then_set_back_3190983.txt`.
