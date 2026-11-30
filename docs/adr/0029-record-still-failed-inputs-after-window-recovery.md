# Record the inputs a window recovery still failed

## Context

A window recovery (ADR-0025) can leave inputs unprocessed (11-27: one file
killed at the memory limit twice). Nothing recorded them, and the only link
from a worker to its input file is inside the worker's log.

## Decision

`scripts/failed_inputs.py`, called at the start of each `window_recovery.py`
run, handles the newest recovery in the State File's `window_recovery`
section that is not yet in `failed_inputs`. The previous recovery is a day old
by then; a still-running one is skipped and retried.

1. The failed inputs are the files still in the recovery's Recovery Dataset: it
   is a shrinking dataset, so after the DAG finishes they are exactly the
   unprocessed ones. No Output Definition lookup.
2. `log_analyser/failed_workers.sh --checkall` fetches the DAG's logs into its
   default `/tmp/failed_workers/<dag>` with no prompt (recoveries are small).
   A worker's input is the `export PARENT_FILE_SAM=<file>` line of its `.out`
   (empty for a worker SAM refused). The reason is `failed.tsv`'s cause column.
3. One TSV row per file: `input_file, recovery_submission, dag (`<cluster>@<schedd>`), worker (`<cluster.proc>@<schedd>`),
   reason, log_path`. A file no log names gets worker `?`. The mapped worker's
   `.out`/`.err` are copied to `failed_joblogs/<input file>.{out,err}`, never
   overwriting.
4. `failed_inputs[<submission_id>] = {dag, failed, unmapped}` in the State File
   is both the done marker and the counts.

`--failed-inputs-all` does the same for every recorded recovery, then exits
without recovering, for the first run over an existing campaign. Errors are
logged and never block the new recovery.

## Consequences

- `--checkall` fetches every log of the DAG (about 25 minutes per DAG): fine
  for a recovery of under ten files, slow for the catch-up run.
- `log_analyser/` is a copy of `../log_analyser`; it does not follow upstream.
