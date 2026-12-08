"""recovery: the seam to scripts/recovery/run_recovery.sh; see docs/adr/0010, 0011.
evaluate_and_run_recovery() runs it and is_handled() says whether it reached
a conclusive outcome; when it runs is decided in stage_wrap_up.py.
"""

import logging
import math
import os
import re
import subprocess

import output_definitions
import sam_client
import state

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
RECOVERY_SCRIPT = os.path.join(SCRIPT_DIR, "run_recovery.sh")
RECOVERY_SCRIPT_TIMEOUT_SECONDS = 3600

NO_RECOVERY_NEEDED_MARKER = "NO_RECOVERY_NEEDED"
# Recovery is needed when the completed fraction of the Input Dataset is at or below this (docs/adr/0010).
RATIO_THRESHOLD = 0.98


def is_handled(cfg):
    """Whether recovery already reached a conclusive outcome for this
    config; see docs/adr/0019."""
    return state.read(cfg, "recovery_handled", False) is True


def _mark_handled(cfg):
    state.write(cfg, "recovery_handled", True)


def _direct_output_names(cfg):
    """Names of the recorded depth-one Output Definitions. Raises
    OutputDefinitionsError when there are none."""
    names = [d["name"] for d in output_definitions.recorded_output_definitions(cfg) if d["depth"] == 1]
    if not names:
        raise output_definitions.OutputDefinitionsError("no depth-one output definition is recorded")
    return names


class RecoveryScriptError(RuntimeError):
    def __init__(self, returncode, stderr):
        super().__init__(f"run_recovery.sh failed: exit {returncode}\n{stderr}")
        self.returncode = returncode


# run_recovery.sh exits 2, 5 and 6 when a samweb call failed.
SAMWEB_EXIT_CODES = {2, 5, 6}


def run_recovery_script(input_dataset, campaign_name, prestage_log, output_names):
    """Returns (ratio, threshold, dataset_name); ratio/dataset_name are None
    when not applicable. Raises RuntimeError on any other failure."""
    result = subprocess.run(
        [RECOVERY_SCRIPT, input_dataset, campaign_name, prestage_log, *output_names],
        capture_output=True, text=True, timeout=RECOVERY_SCRIPT_TIMEOUT_SECONDS,
        env={**os.environ, "RATIO_THRESHOLD": str(RATIO_THRESHOLD)},
    )
    if result.returncode != 0:
        raise RecoveryScriptError(result.returncode, result.stderr)
    ratio_line, threshold_line, outcome_line = result.stdout.strip().splitlines()
    ratio = None if ratio_line == "N/A" else float(ratio_line)
    threshold = float(threshold_line)
    dataset_name = None if outcome_line == NO_RECOVERY_NEEDED_MARKER else outcome_line
    return ratio, threshold, dataset_name

NFILES_SPLIT = re.compile(r"nfiles\(\s*(\d+)")


def _set_max_splits(cfg, session, dataset):
    """Once the stage reads the Recovery Dataset, max_splits is the number of
    slices that dataset needs: ceil(its files / N) for the stage's nfiles(N)
    split. Kept in the State File, where it wins over the ini. Left alone when
    the split type is not nfiles(N) or the files cannot be counted."""
    split_type = session.get_stage_params().get("cs_split_type") or ""
    if not split_type.strip():
        # A per-slice stage has no split type, so POMS launches the whole
        # Recovery Dataset in one Submission (docs/adr/0100).
        cfg["max_splits"] = 1
        state.write(cfg, "max_splits", 1)
        logging.info("recovery: no split type -- the recovery dataset is one slice, max_splits is now 1")
        return
    match = NFILES_SPLIT.search(split_type)
    if not match or int(match.group(1)) <= 0:
        logging.info("recovery: split type %r is not nfiles(N) -- max_splits stays %d", split_type, cfg["max_splits"])
        return
    try:
        files = sam_client.get_sam_client(cfg["experiment"]).countFiles(defname=dataset)
    except Exception as e:
        logging.exception(
            "recovery: could not count the files of %s -- max_splits stays %d", dataset, cfg["max_splits"],
            extra={"failure": "sam_error", "detail": f"counting {dataset}: {type(e).__name__}: {e}"[:120]},
        )
        return
    if files <= 0:
        return
    cfg["max_splits"] = -(-files // int(match.group(1)))
    state.write(cfg, "max_splits", cfg["max_splits"])
    logging.info(
        "recovery: %s has %d file(s), split %s -- max_splits is now %d", dataset, files, split_type, cfg["max_splits"],
    )


MEMORY_KEY = "-Osubmit.memory="
MEMORY_FACTOR = 1.5
MEMORY_SECTION = "recovery_memory"
_MEMORY = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(GB|MB)\s*$", re.IGNORECASE)


def _raise_memory(cfg, session, stage):
    """The retried inputs failed once, so give the recovery slice ceil(1.5 x) the
    stage's `-Osubmit.memory=`, with x in GB (MB / 1024) and the result in whole
    GB. Left alone when the stage has none, it is not `<number>GB|MB`, or it is 0.
    The raised value is recorded in the State File (`recovery_memory`), so a
    retried recovery never raises it twice. Raises RuntimeError when POMS
    refuses the update."""
    raised_before = state.read(cfg, MEMORY_SECTION)
    if raised_before:
        logging.info("recovery: memory already raised to %s", raised_before)
        return
    current = next((v for k, v in stage.get("param_overrides") or [] if k == MEMORY_KEY), None)
    match = _MEMORY.match(current or "")
    if not match:
        logging.info("recovery: no readable %s in the stage -- memory stays %r", MEMORY_KEY, current)
        return
    gigabytes = float(match.group(1)) / (1024 if match.group(2).upper() == "MB" else 1)
    if gigabytes <= 0:
        return
    raised = f"{math.ceil(gigabytes * MEMORY_FACTOR)}GB"
    logging.info("recovery: memory %s -> %s for the recovery slice", current, raised)
    session.update_stage_params({MEMORY_KEY: raised})
    state.write(cfg, MEMORY_SECTION, raised)


def evaluate_and_run_recovery(cfg, session):
    """Runs at most once per campaign stage. Reads the recorded Output
    Definitions and never infers them. The switch to the Recovery Dataset is
    the commit point: memory is raised before it, and recovery is marked
    handled right after it, so a failure before it retries everything next
    run and a failure after it leaves the next ordinary runs to submit the
    recovery slices. Returns
    'output_definitions_failed' | 'recovery_script_failed' |
    'no_recovery_needed' | 'recovery_memory_failed' | 'recovery_switch_failed' |
    'recovery_plan_failed' | 'recovery_submitted' | 'recovery_submit_failed'."""
    from poms_auto_submit import EXHAUSTED, SUBMITTED, full_input_dataset, persist_last_split, plan_next_slices, submit_plan

    stage = session.get_stage_params()
    # The stage's own dataset is only the last slice; see docs/adr/0100.
    input_dataset = full_input_dataset(cfg["input_dataset_template"])
    prestage_log = os.path.join(cfg["cache_dir"], f"recovery_{session.campaign_stage_id}_prestage.log")

    try:
        output_names = _direct_output_names(cfg)
    except Exception as e:
        # Any SAM, POMS or import failure: nothing conclusive was learned.
        logging.exception(
            "recovery: no usable output definitions recorded -- will retry next run",
            extra={"failure": output_definitions.failure_mode(e)},
        )
        return "output_definitions_failed"

    try:
        ratio, threshold, recovery_dataset = run_recovery_script(
            input_dataset, cfg["campaign_name"], prestage_log, output_names
        )
    except (subprocess.SubprocessError, OSError, RuntimeError, ValueError) as e:
        logging.exception(
            "recovery: run_recovery.sh failed -- will retry next run",
            extra={"failure": "sam_error" if getattr(e, "returncode", None) in SAMWEB_EXIT_CODES else "recovery_failed"},
        )
        return "recovery_script_failed"

    if recovery_dataset is None:
        if ratio is None:
            logging.info("recovery: no recovery needed (input dataset has 0 files)")
        else:
            logging.info("recovery: no recovery needed (output/input ratio: %.2f > %.2f)", ratio, threshold)
        _mark_handled(cfg)
        return "no_recovery_needed"

    logging.info("recovery: needed (output/input ratio: %.2f <= %.2f) -- dataset=%s", ratio, threshold, recovery_dataset)

    try:
        _raise_memory(cfg, session, stage)
    except RuntimeError:
        logging.exception(
            "recovery: could not raise the memory -- nothing switched, will retry next run",
            extra={"failure": "recovery_failed"},
        )
        return "recovery_memory_failed"

    try:
        session.set_recovery_input_dataset(recovery_dataset)
    except RuntimeError:
        logging.exception(
            "recovery: could not switch the stage to the recovery dataset -- will retry next run",
            extra={"failure": "recovery_failed"},
        )
        return "recovery_switch_failed"
    _mark_handled(cfg)
    persist_last_split(cfg, 0)
    cfg["last_split"] = 0
    _set_max_splits(cfg, session, recovery_dataset)

    try:
        plan = plan_next_slices(cfg, session)
    except RuntimeError:
        # The stage is already on the Recovery Dataset and recovery is
        # handled, so the ordinary next run submits the recovery slices.
        logging.exception(
            "recovery: could not fetch POMS progress after resetting input dataset",
            extra={"failure": "poms_unavailable"},
        )
        return "recovery_plan_failed"

    result = submit_plan(cfg, session, plan, set_input_dataset=False)
    if result != SUBMITTED:
        # A failed launch is already logged by submit_plan().
        if result == EXHAUSTED:
            logging.error(
                "recovery: submit_next_slice() returned None immediately after resetting cs_last_split",
                extra={"failure": "recovery_failed", "detail": "nothing launched after the dataset reset"},
            )
        return "recovery_submit_failed"

    logging.info(
        "recovery: submitted %d slice(s) against recovery dataset=%s", len(plan), recovery_dataset,
        extra={"alert": f"recovery submitted: {len(plan)} slice(s) against {recovery_dataset}"},
    )
    return "recovery_submitted"
