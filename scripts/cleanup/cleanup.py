"""cleanup: retires a finished Campaign Stage's duplicate output files and
turns the stage off. run_cleanup() is the module's one interface, same
convention as recovery.py's evaluate_and_run_recovery(); all
eligibility/readiness checking lives in campaign_snapshot.py's
CampaignSnapshot.cleanup_ready() -- by the time run_cleanup() is called, the campaign is
already known to be done.
"""

import logging

import duplicate_cleanup
import output_definitions
import sam_client
import state

RETRY_NOTE = "switch stays on, will retry next run"


def prefetch(cfg, sam=None, dry_run=False):
    """Keeps the cleanup's metadata cache current: reads the metadata of the
    files the recorded Output Definitions gained since the last run, so the
    plan finds it filled. Does nothing without do_cleanup, recorded
    definitions, or once a plan exists, and never on a dry run. Logs nothing
    unless it fails, and then it mails (a SAM error) and the next run tries again."""
    if dry_run or not cfg["do_cleanup"] or (state.read(cfg, "cleanup") or {}).get("plan_path"):
        return
    definitions = output_definitions.recorded_output_definitions(cfg)
    if not definitions:
        return
    sam = sam_client.get_sam_client(cfg["experiment"], sam)
    try:
        duplicate_cleanup.prefetch_metadata(cfg, definitions, sam)
    except Exception as e:
        logging.error(
            "cleanup: metadata prefetch failed (%s) -- will retry next run", e, exc_info=True,
            extra={"failure": output_definitions.failure_mode(e), "detail": f"metadata prefetch: {e}"[:120]},
        )


def run_cleanup(cfg, session, sam=None, dry_run=False):
    """Plans, retires and verifies the duplicates of the Output Definitions
    recorded in the State File (never inferred here; it does nothing without
    them), then turns the switch off in the State File. `sam` is the
    SAM client; the real one when None. Any failure leaves the switch on.
    A dry run writes the plan file and the lists of the full paths of the
    files it would retire; it records nothing in the State File and changes
    nothing in SAM. Returns True when the cleanup (or the dry run) went through."""
    from poms_auto_submit import persist_switch

    definitions = output_definitions.recorded_output_definitions(cfg)
    if not definitions:
        logging.info("cleanup: no output definitions recorded -- %s", RETRY_NOTE)
        return False

    sam = sam_client.get_sam_client(cfg["experiment"], sam)

    result = duplicate_cleanup.clean_definitions(cfg, definitions, sam, dry_run=dry_run)

    if result["skipped"]:
        logging.info(
            "cleanup: %d file(s) left in place, has children outside the plan (listed in %s)",
            len(result["skipped"]), result["plan_path"],
        )
    if result["retired_files_lists"]:
        logging.info(
            "cleanup: full paths of the files to retire are listed in %s", ", ".join(result["retired_files_lists"]),
        )
    if result["bad_inputs"]:
        logging.error(
            "cleanup: verification failed for %d input(s): %s -- %s",
            len(result["bad_inputs"]), ", ".join(sorted(result["bad_inputs"])), RETRY_NOTE,
            extra={"failure": "cleanup_failed", "detail": f"verification failed for {len(result['bad_inputs'])} input(s)"},
        )
        return False
    if result["failure"]:
        logging.error(
            "cleanup: failed (%s) -- %s", result["failure"]["error"], RETRY_NOTE,
            extra={"failure": "cleanup_failed", "detail": str(result["failure"]["error"])[:120]},
        )
        return False
    if dry_run:
        logging.info("dry-run: plan written to %s -- nothing retired, switch left on", result["plan_path"])
        return True

    if cfg.get("do_migration"):
        logging.info("cleanup: done and verified -- switch stays on for the SBN migration")
        return True
    logging.info(
        "cleanup: verified -- everything is done",
        extra={"alert": "everything done: cleanup verified, switch turning off"},
    )
    persist_switch(cfg, False)
    cfg["switch"] = False
    logging.info("cleanup: done and verified -- switch turned off")
    return True
