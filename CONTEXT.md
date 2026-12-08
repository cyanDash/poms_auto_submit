# poms_auto_submit

Hourly cron script that checks a POMS campaign stage's progress and submits the next slice when it's ready. This context is small and single-purpose: decision logic (when/how much to submit) plus one seam out to POMS.

## Language

**Campaign**:
A named group of one or more Campaign Stages in POMS. `poms_auto_submit` only ever watches one Campaign Stage per run, identified by `campaign_name` + `campaign_stage_name` in `config.ini`, and its decisions are scoped to that one Campaign Stage only (see docs/adr/0003-drop-campaign-wide-concurrency-cap.md) — it does not look at what other Campaign Stages in the same Campaign are doing.

**Campaign Stage**:
One node in a Campaign's processing pipeline, identified by `campaign_stage_id`/`name`, configured via `param_overrides` (a list of `[key, value]` pairs). In general a Campaign Stage can consume an earlier Campaign Stage's output as its Input Dataset, so a Campaign can chain several of them (e.g. a separate gen stage feeding a separate reco stage). Current SBND production convention avoids that: everything runs as a single Campaign Stage containing multiple Executables (gen→g4→detsim→reco1→reco2→caf), because chaining stages means copying output files back to dCache and back to a worker node for the next stage, which has lost files before. Running one Campaign Stage keeps files on the worker node the whole way through.
_Avoid_: "stage" alone when a Campaign Stage's internal Executables are the actual topic — say Executable.

**Executable**:
One step (`gen`, `g4`, `detsim`, `reco1`, `reco2`, `caf`, ...) run inside a single Campaign Stage under the current one-Campaign-Stage-per-pipeline convention. Configured by one `-Oglobal.fclfileN=` param override per Executable (`fclfile1`..`fclfile6` for a 6-step chain).

**PomsSession**:
The seam to `poms_client`. Constructed once per run from `(pc, cfg)`; owns identity setup (`update_session_experiment`/`update_session_role`), resolves and caches `campaign_stage_id`, and normalizes every quirky `poms_client` response shape ((ok, data) tuples, bare strings, redirect URLs with the id in the query string) behind plain method returns. Decision logic never sees `pc` or a raw POMS response. Also owns a local on-disk cache (the `submissions` section of the State File) of each Submission's immutable `jobsub_job_id`/`subgroup`, so a Submission already seen in a past run never needs a fresh `submission_details()` call for those two fields again (see docs/adr/0008-cache-static-submission-fields.md).
_Avoid_: PomsGateway, poms_client wrapper.

**State File**:
The one file of internal state the script keeps per config, `logs/<campaign_name>/state_<ini name>.json`. One top-level section per owner: `submissions` (PomsSession's cache), `stragglers`, `recovery_handled` (set right after the stage is switched to the Recovery Dataset), `recovery_memory` (the memory recovery raised the stage to, so a retry never raises it twice), `max_splits` (set from the Recovery Dataset's size when recovery switches to it, docs/adr/0028, or to `last_split` when POMS answers "no more splits" first; wins over the ini), `milestones` (milestone mails already sent once, see docs/adr/0025), `failure_streaks` (consecutive failing runs per alert mode), `output_definitions` (written only by `scripts/sam/output_definitions.py`, once, when `do_recovery` or `do_cleanup` is on and either no splits are left or a Submission that is not a test one is past half way, docs/adr/0033; recovery and cleanup only read it), `last_split` (a copy of POMS's `cs_last_split`, taken every run; with `max_splits`, written only by `scripts/jobs/splits_accounting.py`, docs/adr/0042, 0043), `switch` (turned off only by Stage Wrap-up, once its last enabled step has finished), `migration` (Output Definition -> `{host, session, log, status}`), `cleanup` (`{plan_path, done, finished}`: the duplicate cleanup's plan file, the Output Definitions already cleaned, and whether verification passed; deleting the section makes the next run plan afresh). A `--dry-run` writes neither `output_definitions` nor `cleanup`. Operators set the config and the script never writes it; the script alone writes the State File. Two configs for the same Campaign Stage have separate State Files (see docs/adr/0020).
_Avoid_: cache file, marker file.

**Run**:
One execution of `poms_auto_submit.py` for one config, normally one hourly cron call, bracketed in the log by the `run start` and `run end` markers. A Run looks at one Campaign Stage, may submit zero, one or two Submissions, and may advance Stage Wrap-up. Streaks and stagger counts are counted in Runs.
_Avoid_: using "run" for a Submission or for a whole Campaign Stage.

**Campaign Snapshot**:
One reading of the Campaign Stage's Submissions (window from `PomsSession.get_progress()`) plus each one's `condor_q` progress, taken once per run (`scripts/jobs/campaign_snapshot.py`). It answers every question about what is in flight: slices to plan and their Subgroups, whether anything is still running, and which Stragglers exist. Whether a Stage Wrap-up step may start is decided by Stage Wrap-up, which asks the snapshot whether anything is still running. It only reads; submitting, `condor_rm`, recovery, cleanup and State File writes stay with the callers. Immutable: a launch changes what is in flight, so the run takes a fresh one before Stage Wrap-up (see docs/adr/0021).
_Avoid_: progress cache, status object.

**Submission**:
POMS's general term for one `launch_jobs` call against a campaign stage. Has a `submission_id`, a Status, and `pct_complete`. This script makes no code-level distinction between a Submission and a Slice — mechanically it just launches jobs per the stage's configured parameters, for any campaign.

**Status**:
A Submission's state in POMS, per the server's `statusmap` (confirmed live against a real `submission_details()` response, see docs/poms_client_gotchas.md): `New`, `LaunchFailed`, `Idle`, `Running`, `Held` (requested more grid resources than it's allowed), `Failed`, `Completed`, `Located`, `Removed`, `Cancelled` (manually cancelled by a user), `Awaiting Approval`, `Approved`. Fixed set, established POMS/forms vocabulary. A Submission flips from `Running` to `Held` as soon as any of its jobs get held, even if only a small fraction of e.g. a 10k-job Submission — so `Held` is still in-flight, not done. POMS Status is advisory only: it can be wrong in both directions (false `Completed`/`Located`/`Failed`, false `pct_complete=100.0`, observed live after the 2026-09 outage). `condor_q` is authoritative for whether a Submission is in flight; a Submission with a `jobsub_job_id` whose DAG `condor_q` does not show is not in flight, whatever its Status. Status is only the tiebreak for a Submission with no `jobsub_job_id` yet (active Status holds the slot, terminal frees it); it is never logged. See docs/adr/0041-a-dag-gone-from-condor-q-is-not-running.md, docs/adr/0017-poms-status-is-advisory-condor-q-gates-in-flight.md and, for the earlier design, docs/adr/0007-condor-q-primary-progress-source.md.

**Slice**:
A Submission that processes one batch of a campaign stage's Input Dataset, because the grid can only run so many jobs at once (e.g. 50,000 input files, 1,000 jobs per batch → 5 slices). Whether a given Submission is genuinely a Slice is a matter of production convention, not code: `production`-role campaigns always build an Input Dataset (even for from-scratch generation — see Input Dataset), so their Submissions are true Slices; `analysis`-role campaigns typically don't bother with one, so "Slice" there is habitual/loose terminology for "Submission."
_Avoid_: using "Slice" and "Submission" as if they were always identical — see above.

**Test Launch**:
A `launch_jobs` call made with `test_launch=true` that submits a small number of real jobs using the Campaign Stage's `test_param_overrides` instead of its normal `param_overrides`. Lets you debug a campaign's configuration cheaply — a real but small run — before committing to a full-size Slice. When `config.ini`'s `[decision] test_launch` is true, `poms_auto_submit` makes the run only a Test Launch, outside the planning machinery: one `launch_jobs` call, no in-flight check, `last_split`, straggler, recovery or cleanup handling (it also bypasses the `switch` and the lock, and only PomsSession's `submissions` cache touches the State File), and the subgroup comes from the stage's `test_param_overrides`; it does not use `poms_client.py`'s `launch_campaign_stage_jobs()`/`launch_campaign_jobs()` wrappers to do so (see docs/poms_client_gotchas.md).
_Avoid_: confusing with this script's own `--dry-run` flag, which skips calling POMS entirely rather than submitting a small real test batch.

**Input Dataset**:
The SAM dataset of fcl files a campaign stage consumes as input, dividing its total work into batches. Even a campaign generating events entirely from scratch (no real input data) still builds one under production convention: each fcl file has no event data, just a run/subrun/event-number baked in, which the stage's executables read as that batch's identity. This is why `production`-role campaigns always have an Input Dataset and `analysis`-role campaigns typically don't.

**Launch failure**:
POMS accepts a `launch_jobs` call and then sets the Submission to `LaunchFailed`, so it never gets a `jobsub_job_id`. `PomsSession.submit_next_slice()` raises `LaunchFailed` as soon as it sees the Status. POMS has already counted the launch in `cs_last_split`, so the script sets it back and the next run retries the same batch (see docs/adr/0026, docs/adr/0043). A `launch_jobs` call the POMS proxy cuts off (HTTP 502) is not a failure: POMS goes on launching, and the script waits for the new Submission to be listed and follows it (docs/adr/0044).

**Straggler**:
A Submission in the window with 50 or fewer unfinished jobs once no splits are left. "Unfinished" is `DAG_NodesTotal - DAG_NodesDone - DAG_NodesFailed`, so a failed job counts as leaving the unfinished set. Tracked run to run so a Straggler that stops making progress can be removed before recovery (see docs/adr/0018). It is removed only when a recovery follows (`do_recovery` on, recovery not yet handled); otherwise it is left running and the operator is mailed once, after 6 runs without progress, with the lowest output completion of the depth-one Output Definitions (docs/adr/0039).
_Avoid_: Held Submission (a Straggler is judged by progress, not by Status).

**Stagger count**:
Consecutive runs in which a Straggler's unfinished count failed to drop by 5 from the last time it did. A Straggler is removed with `condor_rm` when it reaches 3.

**Subgroup**:
The `pro`/`standard` priority lane a slice's jobs run in, set via the `-Osubmit.subgroup=` param override. Only the `production` role may hold `pro`, and only one slice at a time.

**Stage Wrap-up**:
The ordered steps a Campaign Stage goes through once it has no splits left: recovery, then cleanup, then the SBN Migration, each only when its `do_*` flag is on, and finally the switch turning off with the one "everything done" mail. Every step waits until nothing is running at all per `condor_q` and there is a Submission history, and starts only after the one before it has finished (see docs/adr/0040). Recovery is the odd step: when it submits slices against a Recovery Dataset, the stage goes back to ordinary submitting, and Stage Wrap-up starts again once those splits are used up.
_Avoid_: finish sequence, end of stage, post-processing.

**SBN Migration**:
The last step of a Campaign Stage when `do_migration` is on: after cleanup has finished, each Output Definition is mirrored from SBND SAM to SBN SAM by one detached job on its own GPVM: the three least loaded (15-minute load, read with `uptime`) of the idle sbndgpvm01-07, never the one running the cron (see docs/adr/0032). The checks around the mirror run as queries on 200 files, not per file (`scripts/migration/MIRROR_SCRIPTS/`, a copy of the mirror directory's scripts with the checks rewritten, docs/adr/0034). A definition with any file only on scratch is held, because the mirror script skips scratch locations. A started definition is never relaunched; the switch turns off only when every definition is verified in SBN (see docs/adr/0027).

**Recovery Dataset**:
A follow-up Input Dataset built once a Campaign Stage's original Input Dataset is exhausted (see Submission) and its last Submission has finished successfully. Built via a SAM `not isparentof:` dimension selecting the original Input Dataset's files that never became a parent of *all* of the stage's depth-one Output Definitions (missing even one counts as incomplete; the names come from `scripts/sam/output_definitions.py`, not from the shell script), named `<input_dataset>_<campaign_name>_recovery_campaign`. Only built when the fraction of the original Input Dataset that did complete falls at or below a fixed threshold (see `scripts/recovery/run_recovery.sh`, `docs/adr/0010`, `docs/adr/0011`).

**Output Definition**:
A SAM definition holding one kind of output file of a Campaign Stage, named by the files' `Dataset.Tag`. Recorded in the State File as `{name, depth}`, where depth counts generations below the input file (1 = direct child). Inferred by `scripts/sam/output_definitions.py` from the metadata postscript (its names are verified against SAM: files exist and their first parents reach the Input Dataset) and cross-checked against lineage, because an input file can be shared by several campaigns and lineage alone cannot tell their outputs apart (see docs/adr/0023). Inferred once, as soon as a real Submission is past half way (a try that fails before the stage has no splits left is silent) or, failing that, when the stage has no splits left, before recovery is evaluated; recovery (depth-one ones only) and cleanup read the recorded section and never infer.
_Avoid_: output dataset.

**Output Tier**:
One kind of output a Campaign Stage writes per input file (reco1, larcv, caf, flat caf, histograms, ...). Each Output Tier has one Output Definition. In a standard campaign every tier is a direct child of the initial fcl file (depth 1), so the tiers of one input are siblings and lineage cannot tell which reco1 file belongs with which larcv file. Cleanup works through the definitions deeper first, and within a depth in a fixed tier order, youngest first: `flatcaf`, `caf`, `histreco2`, `larcvreco1`, `reco1` (`TIER_ORDER` in `scripts/cleanup/duplicate_cleanup.py`). A definition's tier is its name ending `_<tier>_sbnd`; a definition with no known tier is cleaned after all known tiers (deeper ones still first, unknown ones by name) with a warning that the order is a guess. Each definition is verified before the next starts.
_Avoid_: stage, Executable (one Executable can write several Output Tiers).

**Kept Worker**:
The one grid job whose output files cleanup keeps for an input, across all Output Tiers. A worker is identified by the SAM process id its files share. Per input it is the process id with files in the most Output Definitions, lowest id on a tie. A file of another worker is retired in SAM only when another live file stays in the same (input, Output Definition); a definition the Kept Worker lacks keeps one file from the next-best worker and the input is marked `mixed_workers` in the plan; nothing is deleted from disk, and the retired files are listed with full paths in `logs/<campaign_name>/cleanup/<definition>_retired_files.txt`, the only record of them because SAM cannot list a retired file (see docs/poms_client_gotchas.md). In a chained campaign (a deeper Output Tier written by other jobs) the Kept Worker is chosen among the files nearest the input, counting the definitions covered by its files and their descendants; files under a retired file are retired, and the files under each kept file get a Kept Worker of their own by the same rule, so one consistent chain is kept. If a file of a group has no process id, there is no Kept Worker: the first file by name is kept in each definition (see docs/adr/0022).
_Avoid_: keeper, best file.

**Campaign Type** (`data` / `mc`):
Not a POMS field — inferred by `scripts/recovery/run_recovery.sh` from whether the Input Dataset's first file's name contains `data_EventBuilder`. A `data` campaign's Recovery Dataset gets prestaged from tape before its recovery slice is submitted; an `mc` (Monte Carlo) campaign's files were never written to tape from a detector, so prestaging is skipped.

**Alerter**:
The one module (`scripts/core/alert.py`) that mails the operator and turns a run's handled failures into its exit code. Built once per config as `cfg["alert"]` from the ini's `[email] to` (no section, key or value means no mail; a `--dry-run` never mails or records streaks). A script calls `activate`, wraps its run in `guard(name)` and returns `finish()`. Modules that must not import it (PomsSession, recovery, cleanup, stragglers) log with `extra={"failure": mode, "detail": text}` using a mode from `alert.MODES` (each has an exit code and a streak threshold: notified at once, or only after 3 runs in a row), or `extra={"alert": subject}` for a milestone; `extra={"campaign_stage_id": id}` is kept for the POMS link. The root logger must be at INFO or lower. The mail names the Campaign, links the Submission or Campaign Stage and carries the log from the previous run's start marker (see docs/adr/0025).
_Avoid_: notifier, mailer.

**Role**:
An experiment member's submission privilege level in POMS, held in `cfg["role"]`. `analysis` is the default every experiment member has. `production` is a restricted privilege held only by people trusted to run submissions that produce datasets for the whole experiment to use — it carries priority (see Subgroup) and is the convention under which an Input Dataset always gets built (see Input Dataset). `poms_auto_submit` fixes `cfg["role"]` to `production`: it only ever runs as the `sbndpro` account, whose managed token is pinned to that role (see docs/adr/0004-run-as-sbndpro-with-managed-tokens.md).
