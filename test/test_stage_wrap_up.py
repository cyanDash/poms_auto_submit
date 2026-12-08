"""Stage Wrap-up: the order, the gates and the switch; see docs/adr/0040."""

import logging

import pytest

import stage_wrap_up
import state
from campaign_snapshot import CampaignSnapshot, no_splits_left
from condor_progress import Progress
from helpers import alert_events, make_cfg


def entry(submission_id, status="Completed"):
    return {"submission_id": submission_id, "status": status, "jobsub_job_id": f"{submission_id}@s"}


FINISHED = Progress("finished", 100.0)


def snapshot(cfg, submissions=None, outcomes=None):
    submissions = [entry(1)] if submissions is None else submissions
    outcomes = outcomes or {}
    return CampaignSnapshot(cfg, submissions, lambda e, j: outcomes.get(j, FINISHED))


class Steps:
    """Fakes recovery, cleanup and migration; records what was called."""

    def __init__(self, monkeypatch, cfg, cleanup_ok=True, migration_finishes=True):
        self.calls = []
        self.cfg = cfg
        self.cleanup_ok = cleanup_ok
        self.migration_finishes = migration_finishes
        monkeypatch.setattr(stage_wrap_up.recovery, "evaluate_and_run_recovery", self.recovery)
        monkeypatch.setattr(stage_wrap_up.cleanup, "run_cleanup", self.cleanup)
        monkeypatch.setattr(stage_wrap_up.migration, "advance", self.migration)
        monkeypatch.setattr(
            stage_wrap_up.migration, "is_finished", lambda cfg: bool(state.read(cfg, "fake_migrated", False)),
        )

    def recovery(self, cfg, session):
        self.calls.append("recovery")
        state.write(cfg, "recovery_handled", True)
        return "recovery_submitted"

    def cleanup(self, cfg, session, dry_run=False):
        self.calls.append(("cleanup", dry_run))
        if self.cleanup_ok and not dry_run:
            state.write(cfg, "cleanup", {"finished": True})
        return self.cleanup_ok

    def migration(self, cfg, dry_run=False):
        self.calls.append(("migration", dry_run))
        if self.migration_finishes and not dry_run:
            state.write(cfg, "fake_migrated", True)
        return True


def wrap_cfg(tmp_path, **overrides):
    values = dict(
        do_recovery=False, do_cleanup=False, do_migration=False, last_split=5, max_splits=5,
        cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"),
    )
    values.update(overrides)
    return make_cfg(**values)


def advance(cfg, snap=None, dry_run=False):
    return stage_wrap_up.advance(cfg, object(), snap or snapshot(cfg), dry_run=dry_run)


# --- no_splits_left ---

def test_no_splits_left_true_when_last_split_reaches_max():
    assert no_splits_left(make_cfg(last_split=5, max_splits=5)) is True


def test_no_splits_left_false_when_splits_remain():
    assert no_splits_left(make_cfg(last_split=3, max_splits=5)) is False


# --- gates shared by every step ---

def test_nothing_happens_while_splits_remain(monkeypatch, tmp_path):
    cfg = wrap_cfg(tmp_path, do_recovery=True, do_cleanup=True, last_split=3)
    steps = Steps(monkeypatch, cfg)
    assert advance(cfg) == stage_wrap_up.SPLITS_LEFT
    assert steps.calls == []


def test_nothing_happens_with_no_step_enabled(monkeypatch, tmp_path):
    cfg = wrap_cfg(tmp_path)
    steps = Steps(monkeypatch, cfg)
    assert advance(cfg) == stage_wrap_up.NOTHING
    assert steps.calls == []
    assert state.read(cfg, "switch") is None


def test_every_step_waits_for_a_submission_history(monkeypatch, tmp_path):
    cfg = wrap_cfg(tmp_path, do_recovery=True, do_cleanup=True, do_migration=True)
    steps = Steps(monkeypatch, cfg)
    assert advance(cfg, snapshot(cfg, [])) == stage_wrap_up.WAITING
    assert steps.calls == []


@pytest.mark.parametrize("flag", ["do_recovery", "do_cleanup", "do_migration"])
@pytest.mark.parametrize("submissions, outcome", [
    ([entry(1, "Located")], Progress("live", 99.5)),  # no 98% shortcut any more
    ([entry(1, "Located")], Progress("live", 98.0)),
    ([entry(1, "Failed")], Progress("live", 40.0)),  # a false Failed with a live DAG
    ([dict(entry(1, "Held"), jobsub_job_id=None)], Progress("no_data")),  # POMS-active, no job id yet
    ([entry(1, "Completed")], Progress("error")),
])
def test_every_step_waits_until_nothing_is_running(monkeypatch, tmp_path, flag, submissions, outcome):
    cfg = wrap_cfg(tmp_path, **{flag: True})
    steps = Steps(monkeypatch, cfg)
    assert advance(cfg, snapshot(cfg, submissions, {"1@s": outcome})) == stage_wrap_up.WAITING
    assert steps.calls == []


def test_an_earlier_slice_still_live_holds_every_step(monkeypatch, tmp_path):
    cfg = wrap_cfg(tmp_path, do_cleanup=True)
    steps = Steps(monkeypatch, cfg)
    snap = snapshot(cfg, [entry(1, "Running"), entry(2)], {"1@s": Progress("live", 50.0)})
    assert advance(cfg, snap) == stage_wrap_up.WAITING
    assert steps.calls == []


def test_a_finished_dag_counts_as_done_whatever_poms_says(monkeypatch, tmp_path):
    cfg = wrap_cfg(tmp_path, do_cleanup=True)
    steps = Steps(monkeypatch, cfg)
    advance(cfg, snapshot(cfg, [entry(1, "Failed")]))
    assert steps.calls == [("cleanup", False)]


def test_a_dag_gone_from_the_queue_counts_as_done_even_when_poms_says_held(monkeypatch, tmp_path):
    # The stale "Held" Submissions of a finished campaign (ADR-0041).
    cfg = wrap_cfg(tmp_path, do_cleanup=True)
    steps = Steps(monkeypatch, cfg)
    advance(cfg, snapshot(cfg, [entry(1, "Held")], {"1@s": Progress("no_data")}))
    assert steps.calls == [("cleanup", False)]


def test_a_terminal_status_with_no_condor_data_counts_as_done(monkeypatch, tmp_path):
    cfg = wrap_cfg(tmp_path, do_cleanup=True)
    steps = Steps(monkeypatch, cfg)
    advance(cfg, snapshot(cfg, [entry(1, "Completed")], {"1@s": Progress("no_data")}))
    assert steps.calls == [("cleanup", False)]


# --- recovery ---

def test_recovery_runs_first_and_ends_the_run(monkeypatch, tmp_path):
    cfg = wrap_cfg(tmp_path, do_recovery=True, do_cleanup=True, do_migration=True)
    steps = Steps(monkeypatch, cfg)
    assert advance(cfg) == stage_wrap_up.RECOVERY
    assert steps.calls == ["recovery"]


def test_a_dry_run_does_not_evaluate_recovery(monkeypatch, tmp_path):
    cfg = wrap_cfg(tmp_path, do_recovery=True, do_cleanup=True)
    steps = Steps(monkeypatch, cfg)
    assert advance(cfg, dry_run=True) == stage_wrap_up.RECOVERY
    assert steps.calls == []


def test_cleanup_waits_for_recovery_to_be_handled_and_then_runs(monkeypatch, tmp_path):
    cfg = wrap_cfg(tmp_path, do_recovery=True, do_cleanup=True)
    steps = Steps(monkeypatch, cfg)
    advance(cfg)
    advance(cfg)
    assert steps.calls == ["recovery", ("cleanup", False)]


def test_recovery_alone_never_turns_the_switch_off(monkeypatch, tmp_path):
    cfg = wrap_cfg(tmp_path, do_recovery=True)
    state.write(cfg, "recovery_handled", True)
    Steps(monkeypatch, cfg)
    assert advance(cfg) == stage_wrap_up.NOTHING
    assert state.read(cfg, "switch") is None


def test_wrap_up_never_touches_the_config(monkeypatch, tmp_path):
    config_path = tmp_path / "config.ini"
    config_path.write_text("[decision]\nmax_splits = 5\n")
    cfg = wrap_cfg(tmp_path, do_recovery=True, config_path=str(config_path))
    Steps(monkeypatch, cfg)
    advance(cfg, snapshot(cfg, [entry(1, "Running")], {"1@s": Progress("live", 10.0)}))
    advance(cfg)
    assert config_path.read_text() == "[decision]\nmax_splits = 5\n"


# --- cleanup, migration and the switch ---

def test_a_verified_cleanup_turns_the_switch_off_and_mails_everything_done(monkeypatch, tmp_path, caplog):
    cfg = wrap_cfg(tmp_path, do_cleanup=True)
    Steps(monkeypatch, cfg)
    with caplog.at_level(logging.INFO):
        assert advance(cfg) == stage_wrap_up.DONE
    assert state.read(cfg, "switch") is False and cfg["switch"] is False
    assert alert_events(caplog) == ["everything done: cleanup verified, switch turning off"]
    assert cfg["log_pointers"] == [stage_wrap_up.CLEANUP_POINTER]


def test_a_failed_cleanup_leaves_the_switch_on_and_starts_no_migration(monkeypatch, tmp_path):
    cfg = wrap_cfg(tmp_path, do_cleanup=True, do_migration=True)
    steps = Steps(monkeypatch, cfg, cleanup_ok=False)
    assert advance(cfg) == stage_wrap_up.CLEANUP
    assert steps.calls == [("cleanup", False)]
    assert state.read(cfg, "switch") is None


def test_a_verified_cleanup_starts_the_migration_in_the_same_run(monkeypatch, tmp_path):
    cfg = wrap_cfg(tmp_path, do_cleanup=True, do_migration=True)
    steps = Steps(monkeypatch, cfg, migration_finishes=False)
    assert advance(cfg) == stage_wrap_up.MIGRATION
    assert steps.calls == [("cleanup", False), ("migration", False)]
    assert state.read(cfg, "switch") is None
    assert cfg["log_pointers"] == [stage_wrap_up.CLEANUP_POINTER, stage_wrap_up.MIGRATION_POINTER]


def test_a_finished_cleanup_is_not_run_again_while_the_migration_runs(monkeypatch, tmp_path):
    cfg = wrap_cfg(tmp_path, do_cleanup=True, do_migration=True)
    state.write(cfg, "cleanup", {"finished": True})
    steps = Steps(monkeypatch, cfg, migration_finishes=False)
    advance(cfg)
    advance(cfg)
    assert steps.calls == [("migration", False), ("migration", False)]


def test_the_migration_turns_the_switch_off_once_every_definition_is_verified(monkeypatch, tmp_path, caplog):
    cfg = wrap_cfg(tmp_path, do_cleanup=True, do_migration=True)
    state.write(cfg, "cleanup", {"finished": True})
    Steps(monkeypatch, cfg)
    with caplog.at_level(logging.INFO):
        assert advance(cfg) == stage_wrap_up.DONE
    assert state.read(cfg, "switch") is False
    assert alert_events(caplog) == ["everything done: migration verified, switch turning off"]


def test_without_cleanup_the_migration_follows_recovery(monkeypatch, tmp_path):
    cfg = wrap_cfg(tmp_path, do_recovery=True, do_migration=True)
    steps = Steps(monkeypatch, cfg, migration_finishes=False)
    advance(cfg)
    advance(cfg)
    assert steps.calls == ["recovery", ("migration", False)]


def test_without_cleanup_or_recovery_the_migration_starts_once_nothing_runs(monkeypatch, tmp_path):
    cfg = wrap_cfg(tmp_path, do_migration=True)
    steps = Steps(monkeypatch, cfg, migration_finishes=False)
    assert advance(cfg, snapshot(cfg, [entry(1)], {"1@s": Progress("live", 99.0)})) == stage_wrap_up.WAITING
    assert advance(cfg) == stage_wrap_up.MIGRATION
    assert steps.calls == [("migration", False)]


def test_a_dry_run_writes_the_cleanup_plan_and_goes_no_further(monkeypatch, tmp_path):
    cfg = wrap_cfg(tmp_path, do_cleanup=True, do_migration=True)
    steps = Steps(monkeypatch, cfg)
    assert advance(cfg, dry_run=True) == stage_wrap_up.CLEANUP
    assert steps.calls == [("cleanup", True)]
    assert state.read(cfg, "switch") is None


def test_a_dry_run_never_turns_the_switch_off(monkeypatch, tmp_path):
    cfg = wrap_cfg(tmp_path, do_migration=True)
    state.write(cfg, "fake_migrated", True)
    Steps(monkeypatch, cfg)
    assert advance(cfg, dry_run=True) == stage_wrap_up.DONE
    assert state.read(cfg, "switch") is None


def test_the_everything_done_mail_goes_out_before_the_switch_is_written(monkeypatch, tmp_path, caplog):
    caplog.set_level(logging.INFO)
    cfg = wrap_cfg(tmp_path, do_cleanup=True)
    Steps(monkeypatch, cfg)
    switch_at_alert = []

    class Spy(logging.Handler):
        def emit(self, record):
            if hasattr(record, "alert"):
                switch_at_alert.append(state.read(cfg, "switch"))

    logging.getLogger().addHandler(spy := Spy())
    try:
        advance(cfg)
    finally:
        logging.getLogger().removeHandler(spy)
    assert switch_at_alert == [None]


@pytest.mark.parametrize("started", [
    {"cleanup": {"finished": True}}, {"cleanup": {"plan_path": "p", "done": [], "finished": False}},
    {"migration": {"d1": {"status": "running"}}}, {"recovery_handled": True},
])
def test_an_empty_window_does_not_stop_a_step_that_has_started(monkeypatch, tmp_path, started):
    # get_progress() only lists the last 72h; the migration can take days.
    cfg = wrap_cfg(tmp_path, do_recovery=True, do_cleanup=True, do_migration=True)
    for section, value in started.items():
        state.write(cfg, section, value)
    state.write(cfg, "recovery_handled", True)
    steps = Steps(monkeypatch, cfg, migration_finishes=False)
    assert advance(cfg, snapshot(cfg, [])) != stage_wrap_up.WAITING
    assert steps.calls
