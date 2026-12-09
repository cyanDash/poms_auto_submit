# Output Definitions decide when to infer, and the early try is quiet by logger

## Context

The rule for when to infer the Output Definitions (ADR-0023, ADR-0033: try
early and quietly once a real Submission is past half way, try loudly once no
splits are left) lived in `poms_auto_submit.py`. It kept the early try quiet
with `logging.disable(logging.CRITICAL)`, which silences every logger in the
process for the length of the call, the Alerter's records included.

## Decision

`output_definitions.record_if_due(cfg, session, dry_run, early=False)` owns the
rule: the `do_*` gate, already recorded, the dry-run skip, the failure mode and
the "recorded early" line. `run()` still decides *whether it is early* from the
Campaign Snapshot and calls it from two places.

The module logs through its own logger, `output_definitions.LOG`. The early try
raises only that logger's level for the length of the try and restores it in a
`finally`. Records from other modules are untouched.

## Consequences

- The ADR-0033 rule and its mechanism sit in one file; the rule is tested
  without `run()`.
- PomsSession lines logged during an early try are no longer hidden. Inference
  reads only what PomsSession has cached by then, so none are expected.
- The inference trace's lines carry the logger name `output_definitions`
  instead of `root`, if a log format shows it.
