# A DAG gone from condor_q is not running, whatever POMS says

## Context

ADR-0017 made `condor_q` the authority on what is in flight but kept POMS
Status as the tiebreak when `condor_q` has no data: an active Status (`New`,
`Idle`, `Running`, `Held`) held the slot. Months of running since show
`condor_q` is far more reliable than POMS Status, and the tiebreak blocks for
good. A dry run of Stage Wrap-up on 2026-12-07 against the finished campaign
`SBND2026A_gen1_Run1_Post1e20_beamlight_DATA` (`decode_reco1`) waited forever
on three Submissions (3158451, 3159187, 3159347) that POMS still lists as
`Held` while their DAGs left the queue long ago: `condor_q` on
`86745927@jobsub01.fnal.gov` printed only the header and exited 0. The
"manual intervention needed" warning for such a Submission (`record_stuck`,
the `stuck_no_data` section) only ran while splits were left, so a finished
stage waited without saying why.

## Decision

- A Submission **with** a `jobsub_job_id` whose DAG `condor_q` does not show
  (`no_data`) is not running and holds no slot, whatever its POMS Status.
- A Submission **without** a `jobsub_job_id` still goes by POMS Status: an
  active one holds the slot. This is a launch POMS has not confirmed yet;
  freeing it could launch the same slice twice. Such a launch has its own
  `unconfirmed_launch` mail.
- A DAG in the queue whose node counts read `undefined` (DAGMan has not
  counted them yet) is `live` at 0%, not `no_data`, since `no_data` now frees
  the slot.
- `record_stuck` and the `stuck_no_data` State File section are removed: with
  the rule above it could only fire for a Submission with no job id, which the
  `unconfirmed_launch` mail already covers. A leftover `stuck_no_data` section
  in an old State File is ignored.
- A `condor_q` error still holds every Submission in the window (ADR-0017).

## Consequences

The same rule decides slices to plan, Stage Wrap-up's "nothing running" gate,
and output-expected: all go through `CampaignSnapshot._in_flight`. A POMS
Status of `Held` with no DAG in the queue no longer blocks recovery, cleanup
or the migration. If `condor_q` answers empty for a DAG that is in fact
queued (not seen so far; a failed query exits non-zero and is an error), the
script would submit early or start a wrap-up step while it runs.

## On `new-split-window` (ported 2026-12-07)

Ported from main's `ac5efe8`. This branch has no Stage Wrap-up, migration or
output-expected check: here the rule decides the slices to plan,
`recovery_ready()` and `cleanup_ready()`. The number 0041 matches main's.
