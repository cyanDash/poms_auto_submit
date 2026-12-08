"""Stage Wrap-up: the steps a Campaign Stage goes through once it has no
splits left -- recovery, cleanup, SBN Migration, each when its do_* flag is
on, then the switch off with the one "everything done" mail. advance() is the
module's one interface; it owns the order, the gates and the switch. See
docs/adr/0040-stage-wrap-up-owns-the-order-the-gates-and-the-switch.md.
"""

import logging

import cleanup
import migration
import recovery
import state
from campaign_snapshot import no_splits_left

CLEANUP_POINTER = "The retired file paths and cleanup logs are listed in $LOGS/cleanup/"
MIGRATION_POINTER = "The migration logs can be found in $LOGS/migration/"

SPLITS_LEFT = "splits_left"
WAITING = "waiting"
RECOVERY = "recovery"
CLEANUP = "cleanup"
MIGRATION = "migration"
DONE = "done"
NOTHING = "nothing"


def advance(cfg, session, snapshot, dry_run=False):
    """Take the next Stage Wrap-up step(s) this run. Every step waits until
    nothing is running per `snapshot` (a CampaignSnapshot), and until there is
    a Submission history unless a step has already started. A run that does recovery stops there; a cleanup that
    finishes lets the migration start in the same run. A dry run evaluates
    no recovery, writes the cleanup plan, only reads for the migration and
    never turns the switch off. Returns which step the run ended on."""
    if not no_splits_left(cfg):
        return SPLITS_LEFT
    steps = [
        flag for flag in ("do_recovery", "do_cleanup", "do_migration") if cfg.get(flag)
    ]
    if not steps:
        return NOTHING
    if not snapshot.has_submissions() and not _started(cfg):
        # The window only holds the last 72h (plus anything POMS-active), so an
        # empty one stops nothing once a step has started.
        logging.info("wrap-up: no submission history yet -- waiting")
        return WAITING
    if snapshot.any_still_running():
        logging.info("wrap-up: a submission is still running per condor_q -- waiting")
        return WAITING

    if cfg["do_recovery"] and not recovery.is_handled(cfg):
        if dry_run:
            logging.info("dry-run: would evaluate recovery")
        else:
            recovery.evaluate_and_run_recovery(cfg, session)
        return RECOVERY

    if cfg["do_cleanup"] and not cleanup.is_finished(cfg):
        cleaned = cleanup.run_cleanup(cfg, session, dry_run=dry_run)
        _point_at(cfg, CLEANUP_POINTER)
        if dry_run or not cleaned:
            return CLEANUP

    if cfg.get("do_migration") and not migration.is_finished(cfg):
        migration.advance(cfg, dry_run=dry_run)
        _point_at(cfg, MIGRATION_POINTER)
        if not migration.is_finished(cfg):
            return MIGRATION

    if not (cfg["do_cleanup"] or cfg.get("do_migration")):
        # Recovery alone never turns the stage off, as before Stage Wrap-up.
        return NOTHING
    if dry_run:
        return DONE
    _switch_off(cfg, "migration" if cfg.get("do_migration") else "cleanup")
    return DONE


def _started(cfg):
    """Whether any Stage Wrap-up step has started: recovery handled, or a
    cleanup or migration section in the State File."""
    return recovery.is_handled(cfg) or bool(state.read(cfg, "cleanup")) or bool(state.read(cfg, "migration"))


def _point_at(cfg, pointer):
    pointers = cfg.setdefault("log_pointers", [])
    if pointer not in pointers:
        pointers.append(pointer)


def _switch_off(cfg, last_step):
    logging.info(
        "wrap-up: %s verified -- everything is done", last_step,
        extra={"alert": f"everything done: {last_step} verified, switch turning off"},
    )
    state.write(cfg, "switch", False)
    cfg["switch"] = False
    logging.info("wrap-up: switch turned off")
