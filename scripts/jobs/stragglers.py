"""Track Stragglers and condor_rm the ones that stall, so recovery starts with
nothing running. When no recovery follows, a stalled Straggler is never
removed (its inputs would be lost); the operator is told instead. See
docs/adr/0018-remove-stalled-stragglers-before-recovery.md and docs/adr/0039."""

import logging
from datetime import datetime

import condor_rm
import recovery
import state

# A live DAG with this many unfinished jobs or fewer becomes a Straggler.
STRAGGLER_MAX_UNFINISHED = 50
# Unfinished must fall by this much below the expected value to count as progress.
STAGGER_DROP = 5
# Consecutive stalled runs before the Submission is removed.
STAGGER_LIMIT = 3
# Consecutive stalled runs, when no recovery follows, before the operator is mailed (once per Submission).
STALL_MAIL_RUNS = 6


def _load(cfg):
    records = state.read(cfg, "stragglers", {})
    try:
        return {
            sid: r for sid, r in records.items()
            if isinstance(r, dict) and all(isinstance(r.get(k), int) for k in ("current_unfinished", "expected_unfinished", "stagger_count"))
        }
    except AttributeError:
        return {}


def manage(cfg, snapshot, *, may_remove, remove=None, dry_run=False, now=None, output_completion=None):
    """One run's Straggler pass over a CampaignSnapshot. Only call once no
    splits are left. `may_remove` is whether a recovery follows: if not, a
    run counts as stalled only when no job finished since the last one, a
    stalled Straggler is kept, and after STALL_MAIL_RUNS stalled runs in a row
    it is logged once as a `stalled_jobs` failure (mailed at once), with
    `output_completion()`'s percentage when it gives one. A condor_q error changes no records; a dry run logs what it
    would remove and writes nothing."""
    if not cfg.get("state_file"):
        return
    remove = remove or condor_rm.remove
    moment = now or datetime.now()
    now = moment.isoformat(timespec="seconds")
    previous = _load(cfg)

    if snapshot.condor_error:
        logging.warning("condor_q failed -- trailing job records unchanged")
        return
    progress_by_id = {str(s.get("submission_id")): (s, progress) for s, progress in snapshot.entries()}

    current = {}
    for sid, (s, progress) in progress_by_id.items():
        record = previous.get(sid)
        if progress.outcome != "live" or progress.unfinished is None:
            continue
        if record is None and progress.unfinished > STRAGGLER_MAX_UNFINISHED:
            continue
        if record is None and s.get("outside_window"):
            logging.warning(
                "submission_id=%s is a trailing job (unfinished=%d) outside the 72h window "
                "-- not tracked, remove it manually if it is stuck", sid, progress.unfinished,
            )
            continue

        record = _advance(record, progress.unfinished, now, any_drop=not may_remove)
        if not may_remove:
            if record["stagger_count"]:
                record = _report_stall(s, record, moment, output_completion)
        elif record["stagger_count"] >= STAGGER_LIMIT:
            if _remove(cfg, s, record, remove, dry_run):
                continue
        current[sid] = record

    if not dry_run:
        state.write(cfg, "stragglers", current)


def _advance(record, unfinished, now, any_drop=False):
    """`any_drop`: one finished job since the last run counts as progress,
    instead of a drop of STAGGER_DROP below the expected count."""
    if record is None:
        return {
            "current_unfinished": unfinished, "expected_unfinished": unfinished - STAGGER_DROP,
            "stagger_count": 0, "first_tracked": now, "updated": now, "last_progress": now,
        }
    record = dict(record)
    record["updated"] = now
    previous = record["current_unfinished"]
    record["current_unfinished"] = unfinished
    progressed = unfinished < previous if any_drop else unfinished <= record["expected_unfinished"]
    if progressed:
        record["stagger_count"] = 0
        record["expected_unfinished"] = unfinished - STAGGER_DROP
        record["last_progress"] = now
    else:
        record["stagger_count"] += 1
    return record


def _report_stall(s, record, moment, output_completion=None):
    """Log a stalled Straggler that will not be removed; the first time it
    reaches STALL_MAIL_RUNS, as a `stalled_jobs` failure. Returns the record,
    marked `reported` once that is done."""
    since = record.get("last_progress") or record.get("first_tracked") or record["updated"]
    hours = max(0, round((moment - datetime.fromisoformat(since)).total_seconds() / 3600))
    detail = "submission %s: %d job(s) with no progress for the last %d hour(s)" % (
        s.get("submission_id"), record["current_unfinished"], hours,
    )
    if record["stagger_count"] < STALL_MAIL_RUNS or record.get("reported"):
        logging.info("%s", detail)
        return record
    completion = _read_completion(output_completion)
    if completion is not None:
        detail += f", outputs {completion:.1f}% complete"
    # Below the recovery threshold the outputs are worth more than the time:
    # the stuck inputs likely need more resources, not a stop.
    if completion is not None and completion < 100 * recovery.RATIO_THRESHOLD:
        detail += ". Resubmit with higher resources?"
    else:
        detail += ". Stop the submission?"
    logging.warning(
        "%s Not removed automatically: no recovery follows, so its inputs would be lost.", detail,
        extra={"failure": "stalled_jobs", "detail": detail, "submission_id": s.get("submission_id")},
    )
    return {**record, "reported": True}


def _read_completion(output_completion):
    """The output completion percentage, or None when there is none to read."""
    if output_completion is None:
        return None
    try:
        return output_completion()
    except Exception as e:
        # The mail matters more than the number; it goes out without it.
        logging.warning("could not read the output completion: %s", e)
        return None


def _remove(cfg, s, record, remove, dry_run):
    """Returns True when the record can be dropped (removed, or only pretended to)."""
    sid, jobsub_job_id = s.get("submission_id"), s.get("jobsub_job_id")
    detail = "unfinished=%d stagger_count=%d first_tracked=%s" % (
        record["current_unfinished"], record["stagger_count"], record.get("first_tracked"),
    )
    if dry_run:
        logging.warning("dry-run: would condor_rm submission_id=%s jobsub_job_id=%s %s", sid, jobsub_job_id, detail)
        return False
    if remove(cfg["experiment"], jobsub_job_id):
        logging.warning(
            "submission %s has been removed for stalling (condor_rm of jobsub_job_id=%s, %s)", sid, jobsub_job_id, detail,
        )
        return True
    logging.warning(
        "condor_rm FAILED for stalled trailing job submission_id=%s jobsub_job_id=%s %s -- will retry", sid, jobsub_job_id, detail,
        extra={"failure": "straggler_failed", "detail": f"condor_rm failed for submission {sid}"},
    )
    return False
