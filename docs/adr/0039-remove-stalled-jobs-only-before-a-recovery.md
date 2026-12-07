# Remove stalled Submissions only when a recovery follows

## Context

ADR-0018 removes a Straggler with `condor_rm` after 3 runs without progress, so
recovery starts with nothing running; the removed jobs' inputs land in the
Recovery Dataset. The check ran whenever no splits were left, which is also
true while the last recovery slice runs. A Recovery Dataset is usually under
50 files, and its files are the ones that need more memory and time, so the
whole recovery slice became a Straggler an hour after submission and was
removed about 4 hours later. No recovery follows a recovery, so those inputs
were lost.

## Decision

- Stalled Submissions are removed only when a recovery follows: `do_recovery`
  is on and recovery is not yet handled.
- Otherwise they are still tracked, never removed, and a run counts as
  stalled only when no job finished since the previous run (not ADR-0018's
  drop of 5, which a tail of 4 or fewer long jobs can never make, and which
  would call one finished job "no progress"). After 6 stalled runs in a row the Submission is a `stalled_jobs`
  failure (exit code 24), mailed at once and only once per Submission (the
  Straggler record is marked `reported`); the mail asks what to do with the
  Submission and gives the output completion: for each depth-one Output
  Definition, the share of the original Input Dataset's files that are
  parents of its files (SAM `isparentof:`, so duplicates do not count
  twice), the lowest of them. At or above the recovery threshold
  (`recovery.RATIO_THRESHOLD`, 98%) the mail asks "Stop the submission?";
  below it, "Resubmit with higher resources?", since the stuck inputs are
  then worth getting. Without a number (no definition recorded, a SAM
  error) the mail goes out without it and asks "Stop the submission?".
  `run_recovery.sh` now takes the threshold from recovery.py
  (`RATIO_THRESHOLD` in its environment), so the two cannot drift. The text says "no job progress for the last N hours", counted
  from the record's `last_progress` (or `first_tracked` for older records),
  and does not use the word Straggler.

## Consequences

- With `do_recovery` off, a stalled Submission is no longer removed
  automatically; the operator decides after the mail.
- A stalled Submission at 98% or more still lets cleanup start (ADR-0016).
