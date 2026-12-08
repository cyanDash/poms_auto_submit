#!/usr/bin/env python
"""Check progress, decide whether to submit the next
slice of a POMS campaign stage, update stage params if needed, and submit.

Intended to run from crontab, e.g.:
    0 * * * * /path/to/scripts/poms_auto_submit.py -c /path/to/configs/config.ini 2>&1
"""

import argparse
import configparser
import fcntl
import logging
import os
import sys

import _paths  # noqa: F401  (puts the scripts/ folders on sys.path)
import alert
import cleanup
import output_definitions
import recovery
import sam_client
import stage_wrap_up
import state
import stragglers
from campaign_snapshot import PRO_ELIGIBLE_ROLE, CampaignSnapshot, no_splits_left
from poms_client_bootstrap import setup_poms_client_path
from poms_session import LaunchFailed, PomsSession

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(SCRIPT_DIR)


def load_config(path):
    parser = configparser.ConfigParser()
    if not parser.read(path):
        raise FileNotFoundError(f"could not read config file: {path}")

    setup_poms_client_path()

    campaign_name = parser.get("poms", "campaign_name")
    # One directory per campaign under logs/, holding everything campaign-related
    # (log, lock, state_<ini name>.json) except the config itself.
    campaign_dir = os.path.abspath(os.path.join(os.path.dirname(path), "..", "logs", campaign_name))
    os.makedirs(campaign_dir, exist_ok=True)

    if not parser.has_option("decision", "input_dataset_template"):
        raise ValueError(
            f"{path}: [decision] input_dataset_template is required "
            "(e.g. base_name_slice{n}_files10000); see docs/adr/0100"
        )
    input_dataset_template = parser.get("decision", "input_dataset_template", raw=True)
    if "{n}" not in input_dataset_template:
        raise ValueError(f"{path}: input_dataset_template must contain the {{n}} slice placeholder")
    do_recovery = parser.getboolean("decision", "do_recovery", fallback=False)
    if do_recovery and SLICE_PART not in input_dataset_template:
        raise ValueError(
            f"{path}: with do_recovery, input_dataset_template must be <input>{SLICE_PART}..., "
            "so recovery can read the full <input>; see docs/adr/0100"
        )

    cfg = {
        "experiment": parser.get("poms", "experiment"),
        "role": PRO_ELIGIBLE_ROLE,
        "campaign_name": campaign_name,
        "campaign_stage_name": parser.get("poms", "campaign_stage_name"),
        "pct_complete_threshold": parser.getfloat("decision", "pct_complete_threshold"),
        "submit_two_slices": parser.getboolean("decision", "submit_two_slices", fallback=False),
        "max_splits": parser.getint("decision", "max_splits"),
        "input_dataset_template": input_dataset_template,
        "test_launch": parser.getboolean("decision", "test_launch", fallback=False),
        "do_recovery": do_recovery,
        "do_cleanup": parser.getboolean("decision", "do_cleanup", fallback=False),
        "do_migration": parser.getboolean("decision", "do_migration", fallback=False),
        "log_file": os.path.join(campaign_dir, "poms_auto_submit.log"),
        "lock_file": os.path.join(campaign_dir, "poms_auto_submit.lock"),
    }
    cfg["cache_dir"] = campaign_dir
    # One state file per ini; see docs/adr/0020-one-consolidated-state-file-per-config.md.
    ini_name = os.path.splitext(os.path.basename(path))[0]
    cfg["state_file"] = os.path.join(campaign_dir, f"state_{ini_name}.json")
    # The ini values only seed an ini written before ADR-0020; once the state
    # file holds a value the ini's is ignored.
    cfg["switch"] = state.read(cfg, "switch", parser.getboolean("decision", "switch", fallback=True))
    cfg["last_split"] = state.read(cfg, "last_split", parser.getint("decision", "last_split", fallback=0))
    # Recovery sets it from the Recovery Dataset's size; see recovery._set_max_splits().
    cfg["max_splits"] = state.read(cfg, "max_splits", cfg["max_splits"])
    cfg["alert"] = alert.Alerter(parser, cfg)
    return cfg


def persist_last_split(cfg, last_split):
    state.write(cfg, "last_split", last_split)


def persist_switch(cfg, value):
    state.write(cfg, "switch", bool(value))


def acquire_lock(lock_path):
    lock_fh = open(lock_path, "w")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return None
    lock_fh.write(str(os.getpid()))
    lock_fh.flush()
    return lock_fh


def plan_next_slices(cfg, session, get_condor_progress=None):
    """Decide how many new slices to submit this run and which subgroup each
    gets. Returns a list with one entry per slice (True = pro, False =
    standard), possibly empty. Builds its own CampaignSnapshot; recovery.py
    uses it for the slices after a Recovery Dataset switch."""
    snapshot = CampaignSnapshot.take(cfg, session, get_condor_progress)
    plan = snapshot.slices_to_plan()
    return plan


def _manage_stragglers(cfg, snapshot, dry_run, session=None):
    # Removing a stalled Submission only helps when a recovery will rerun its
    # inputs; after that its inputs would be lost (ADR-0039).
    may_remove = cfg["do_recovery"] and not recovery.is_handled(cfg)

    def output_completion():
        sam = sam_client.get_sam_client(cfg["experiment"])
        # The stage's own dataset is only the last slice; see docs/adr/0100.
        input_dataset = output_definitions.full_input_dataset(cfg) or session.get_stage_params()["dataset"]
        return output_definitions.output_completion(cfg, input_dataset, sam)

    try:
        stragglers.manage(
            cfg, snapshot, may_remove=may_remove, dry_run=dry_run,
            output_completion=output_completion if session is not None else None,
        )
    except OSError:
        logging.exception(
            "trailing job check failed -- continuing with cleanup and recovery", extra={"failure": "straggler_failed"},
        )


def infer_output_definitions(cfg, session, dry_run, early=False):
    """Infers the Output Definitions once, for recovery and cleanup to read;
    see docs/adr/0023. Does nothing unless do_recovery, do_cleanup or
    do_migration is on or they are already recorded. A failure is logged and retried next run. An
    `early` try (a real Submission is past half way, splits are left) is
    silent unless it records them: the outputs may not be there yet, and the
    try once no splits are left reports a failure."""
    if not (cfg["do_recovery"] or cfg["do_cleanup"] or cfg.get("do_migration")):
        return
    if output_definitions.recorded_output_definitions(cfg):
        return
    if early and dry_run:
        return
    if early:
        logging.disable(logging.CRITICAL)
    try:
        sam = sam_client.get_sam_client(cfg["experiment"])
        output_definitions.get_output_definitions(cfg, session, sam, dry_run=dry_run)
    except Exception as e:
        # Any SAM, POMS or import failure: nothing was learned.
        if not early:
            logging.exception(
                "output definitions: could not infer them -- will retry next run",
                extra={"failure": output_definitions.failure_mode(e)},
            )
    finally:
        if early:
            logging.disable(logging.NOTSET)
    if early and output_definitions.recorded_output_definitions(cfg):
        logging.info(
            "output definitions: recorded early, %d definition(s)",
            len(output_definitions.recorded_output_definitions(cfg)),
        )


CLEANUP_POINTER, MIGRATION_POINTER = stage_wrap_up.CLEANUP_POINTER, stage_wrap_up.MIGRATION_POINTER


def log_pointers(cfg):
    """At the end of a run that did cleanup (or migration), says where its
    logs are, so the long paths stay out of the lines above."""
    pointers = cfg.get("log_pointers")
    if pointers:
        logging.info("LOGS=%s/", cfg["cache_dir"])
        for line in pointers:
            logging.info("%s", line)


SUBMITTED, EXHAUSTED, LAUNCH_FAILED = "submitted", "exhausted", "launch_failed"


SLICE_PART = "_slice{n}"


def full_input_dataset(template):
    """The full Input Dataset a slice template is cut from: the template up
    to `_slice{n}` (`<input>_slice{n}_files10000` -> `<input>`)."""
    return template.split(SLICE_PART, 1)[0]


def slice_dataset(cfg, slice_number):
    return cfg["input_dataset_template"].format(n=slice_number)


def submit_plan(cfg, session, plan, set_input_dataset=True):
    """Submit each planned slice in order, persisting last_split after each
    one that counts. Shared with recovery.py; see docs/adr/0012. Unless
    set_input_dataset is False (recovery, whose Recovery Dataset must stay),
    the stage is first pointed at the slice's dataset (docs/adr/0100).
    Returns SUBMITTED; EXHAUSTED if POMS reported the campaign stage exhausted
    partway through; or LAUNCH_FAILED if POMS failed a launch (not counted, so
    the next run retries it, and the rest of the plan is not tried)."""
    for use_pro in plan:
        if set_input_dataset:
            session.set_input_dataset(slice_dataset(cfg, cfg["last_split"]))
        session.set_subgroup(use_pro)
        try:
            submission_id = session.submit_next_slice()
        except LaunchFailed as e:
            logging.error(
                "%s -- not counted; stopping further slice submissions this run", e,
                extra={"failure": "launch_failed"},
            )
            return LAUNCH_FAILED
        if submission_id is None:
            logging.info(
                "submit_next_slice returned no submission (campaign stage exhausted) "
                "-- stopping further slice submissions this run"
            )
            return EXHAUSTED
        cfg["last_split"] += 1
        persist_last_split(cfg, cfg["last_split"])
    return SUBMITTED


def _milestone_seen(cfg, key):
    """Whether the milestone `key` was already mailed; records it when not (State
    File section `milestones`)."""
    seen = state.read(cfg, "milestones", {}) or {}
    if seen.get(key):
        return True
    state.write(cfg, "milestones", {**seen, key: True})
    return False


def _stage_has_no_split_type(session):
    """A per-slice stage must have no split type: POMS would split each slice
    dataset again (docs/adr/0100). Logs the failure and returns False when it
    has one or the stage cannot be read."""
    try:
        split_type = (session.get_stage_params().get("cs_split_type") or "").strip()
    except RuntimeError:
        logging.exception("could not read the stage -- skipping this run", extra={"failure": "poms_unavailable"})
        return False
    if split_type:
        logging.error(
            "the stage has split type %r -- clear it in POMS; nothing submitted", split_type,
            extra={"failure": "split_type_set", "detail": f"split type {split_type!r} set; clear it in POMS"},
        )
        return False
    return True


def run(cfg, dry_run):
    import poms_client as pc

    session = PomsSession(pc, cfg)

    try:
        snapshot = CampaignSnapshot.take(cfg, session)
    except RuntimeError:
        # Non-2xx HTTP (e.g. expired token); skip this cycle, retry next hour.
        logging.exception("could not fetch POMS progress -- skipping this run", extra={"failure": "poms_unavailable"})
        return
    plan = snapshot.slices_to_plan()
    if no_splits_left(cfg):
        infer_output_definitions(cfg, session, dry_run)
        _manage_stragglers(cfg, snapshot, dry_run, session)
    elif snapshot.output_expected():
        infer_output_definitions(cfg, session, dry_run, early=True)
    cleanup.prefetch(cfg, dry_run=dry_run)
    if not plan:
        stage_wrap_up.advance(cfg, session, snapshot, dry_run=dry_run)
        return
    if not _stage_has_no_split_type(session):
        return

    if dry_run:
        subgroup_plan = ["pro" if use_pro else "standard" for use_pro in plan]
        datasets = (
            ["the stage's Recovery Dataset"] if recovery.is_handled(cfg)
            else [slice_dataset(cfg, cfg["last_split"] + i) for i in range(len(plan))]
        )
        logging.info(
            "dry-run: would submit %d slice(s) with subgroup plan=%s against dataset(s)=%s",
            len(plan), subgroup_plan, datasets,
        )
        return

    # A launch changes what is in flight, so recovery looks at a fresh snapshot.
    # Once recovery is handled the stage reads the Recovery Dataset; the slice
    # template must not replace it (docs/adr/0100).
    result = submit_plan(cfg, session, plan, set_input_dataset=not recovery.is_handled(cfg))
    if result == EXHAUSTED:
        message = f"POMS has no more splits: {cfg['last_split']} of {cfg['max_splits']} slices submitted"
        # After recovery the stage reads the Recovery Dataset: running out there is expected, not news.
        stale = cfg["do_recovery"] and recovery.is_handled(cfg)
        logging.info(message, extra=None if stale or _milestone_seen(cfg, "no_more_splits") else {"alert": message})
        # POMS's answer is final: from now on the stage has no splits left (ADR-0040).
        cfg["max_splits"] = cfg["last_split"]
        state.write(cfg, "max_splits", cfg["max_splits"])
        # Infer before recovery can switch the stage to the Recovery Dataset.
        infer_output_definitions(cfg, session, dry_run)
        stage_wrap_up.advance(cfg, session, CampaignSnapshot.take(cfg, session), dry_run=dry_run)
    elif result == SUBMITTED and no_splits_left(cfg):
        logging.info(
            "max_splits reached: %d of %d slices submitted", cfg["last_split"], cfg["max_splits"],
            extra={"alert": f"max_splits reached: {cfg['last_split']} of {cfg['max_splits']} slices submitted"},
        )


def run_test_launch(cfg, dry_run):
    """A Test Launch is outside the planning machinery: one launch_jobs call,
    no recovery, cleanup, straggler or last_split handling. The only State
    File write is PomsSession's submissions cache. The subgroup comes from
    the stage's test_param_overrides."""
    import poms_client as pc

    if dry_run:
        logging.info("dry-run: would submit 1 test launch")
        return
    try:
        if PomsSession(pc, cfg).submit_next_slice() is None:
            logging.info("test launch: POMS reports no more splits in this campaign stage")
    except LaunchFailed as e:
        logging.error("test launch: %s", e, extra={"failure": "launch_failed"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", "-c", default=os.path.join(REPO_ROOT, "configs", "config.ini"), help="path to the campaign ini (default: configs/config.ini)")
    parser.add_argument("--dry-run", action="store_true", help="log decisions without updating params, submitting or retiring; writes the cleanup plan when cleanup is due")
    parser.add_argument("--follow-launch", action="store_true", help="print POMS's launch stdout while waiting for the jobsub id")
    args = parser.parse_args()

    cfg = load_config(args.config)
    cfg["follow_launch"] = args.follow_launch

    handlers = [logging.FileHandler(cfg["log_file"]), logging.StreamHandler()]
    # Silences noisy INFO logs from poms_client's vendored urllib3 on every
    # reused-but-dropped connection to POMS.
    for handler in handlers:
        handler.addFilter(
            lambda record: "Resetting dropped connection" not in record.getMessage()
        )
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=handlers,
    )

    cfg["alert"].activate(args.dry_run)
    logging.info("===== poms_auto_submit run start =====")
    try:
        if cfg["test_launch"]:
            try:
                with cfg["alert"].guard("test launch"):
                    run_test_launch(cfg, args.dry_run)
            except Exception:
                logging.exception("test launch failed")
            return cfg["alert"].finish()

        if not cfg["switch"]:
            logging.info("switch is off in %s, skipping this run", cfg["state_file"])
            return 0

        lock_fh = acquire_lock(cfg["lock_file"])
        if lock_fh is None:
            logging.info("previous run still active (lock held), skipping this run")
            return 0

        try:
            with cfg["alert"].guard("run"):
                run(cfg, args.dry_run)
        except Exception:
            logging.exception("poms_auto_submit run failed")
        finally:
            fcntl.flock(lock_fh, fcntl.LOCK_UN)
            lock_fh.close()

        return cfg["alert"].finish()
    finally:
        log_pointers(cfg)
        logging.info("===== poms_auto_submit run end =====")


if __name__ == "__main__":
    sys.exit(main())
