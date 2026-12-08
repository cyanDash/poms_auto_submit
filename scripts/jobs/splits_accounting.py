"""The split counter (last_split, max_splits) and slice submission. The only
code that writes the two counters, in cfg and the State File together; see
docs/adr/0042-one-writer-for-the-split-counter.md. Recovery submits through
the same path (docs/adr/0012)."""

import logging
import re

import sam_client
import state
from campaign_snapshot import CampaignSnapshot, no_splits_left  # noqa: F401  (no_splits_left re-exported)
from poms_session import LaunchFailed

SUBMITTED, EXHAUSTED, LAUNCH_FAILED = "submitted", "exhausted", "launch_failed"

NFILES_SPLIT = re.compile(r"nfiles\(\s*(\d+)")


def _set(cfg, key, value):
    cfg[key] = value
    state.write(cfg, key, value)


def plan(cfg, session, get_condor_progress=None):
    """One entry per new slice to submit this run (True = pro, False =
    standard), possibly empty, from a fresh Campaign Snapshot."""
    return CampaignSnapshot.take(cfg, session, get_condor_progress).slices_to_plan()


def submit(cfg, session, plan):
    """Submit each planned slice in order, counting each one launched. Returns
    SUBMITTED; EXHAUSTED if POMS has no more splits; or LAUNCH_FAILED (not
    counted, so the next run retries it, and the rest of the plan is not
    tried)."""
    for use_pro in plan:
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
        _set(cfg, "last_split", cfg["last_split"] + 1)
    return SUBMITTED


def mark_exhausted(cfg):
    """POMS answered "no more splits": that is final (docs/adr/0040)."""
    _set(cfg, "max_splits", cfg["last_split"])


def restart_for(cfg, session, dataset):
    """The stage now reads the Recovery Dataset `dataset`: count from zero, and
    max_splits is the number of slices it needs, ceil(its files / N) for the
    stage's nfiles(N) split (docs/adr/0028). max_splits is left alone when the
    split type is not nfiles(N) or the files cannot be counted."""
    _set(cfg, "last_split", 0)
    split_type = session.get_stage_params().get("cs_split_type") or ""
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
    _set(cfg, "max_splits", -(-files // int(match.group(1))))
    logging.info(
        "recovery: %s has %d file(s), split %s -- max_splits is now %d", dataset, files, split_type, cfg["max_splits"],
    )
