# Recovery sets max_splits from the Recovery Dataset's size

## Context

Recovery switches the stage to a Recovery Dataset and resets `last_split` to 0,
but `max_splits` stayed the original campaign's. The Recovery Dataset needs far
fewer slices (BNB Respin: about 6.5k files, one `nfiles(10000)` slice), so
`last_split` never reached `max_splits`. Every hourly run planned a slice POMS
declined ("no more splits"), and cleanup and migration, which wait for
`last_split >= max_splits`, never started.

## Decision

Right after it points the stage at the Recovery Dataset, recovery counts the
dataset's files in SAM and reads the stage's `cs_split_type`. For `nfiles(N)` it
sets `max_splits = ceil(files / N)`, in memory and in the State File section
`max_splits`. `load_config` reads that section, so it wins over the ini (the
script still never writes the ini; ADR-0020).

For any other split type, or when SAM cannot count the files (logged as the
`sam_error` failure), `max_splits` is left as it was.

## Consequences

- After the last recovery slice `last_split == max_splits`, so planning stops
  and cleanup (then migration) become reachable.
- A campaign whose recovery ran before this change keeps its old `max_splits`:
  set it by hand to ceil(files / N) (BNB Respin: 1).
- Editing `max_splits` in the ini after recovery has no effect; edit or delete
  the State File's `max_splits`.

## Update (2026-12-07): a second writer

`max_splits` is also set to `last_split` when POMS answers "no more splits"
first, so the stage counts as having no splits left from then on; see
`docs/adr/0040-stage-wrap-up-owns-the-order-the-gates-and-the-switch.md`.
