import pytest
"""Straggler tracking and condor_rm removal; see docs/adr/0018."""

import json
from helpers import failure_modes
import logging

import stragglers
from campaign_snapshot import CampaignSnapshot
from condor_progress import Progress
from helpers import make_cfg


def live(unfinished):
    return Progress("live", 90.0, unfinished)


FINISHED = Progress("finished", 100.0, 0)


class Env:
    def __init__(self, tmp_path):
        self.cfg = make_cfg(cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), max_splits=1, last_split=1)
        self.tmp_path = tmp_path
        self.removed = []
        self.remove_result = True

    def run(self, progress, submissions=None, dry_run=False, may_remove=True, now=None, completion=None):
        subs = submissions if submissions is not None else [entry(1)]
        stragglers.manage(
            self.cfg, CampaignSnapshot(self.cfg, subs, lambda e, j: progress[j]), dry_run=dry_run,
            remove=lambda e, j: self.removed.append(j) or self.remove_result, may_remove=may_remove, now=now,
            output_completion=completion or (lambda: 99.04),
        )

    def records(self):
        with open(self.tmp_path / "state.json") as f:
            return json.load(f)["stragglers"]


def entry(submission_id, **extra):
    return {"submission_id": submission_id, "status": "Running", "subgroup": None,
            "jobsub_job_id": f"{submission_id}@s", **extra}


def test_more_than_50_unfinished_is_not_tracked(tmp_path):
    env = Env(tmp_path)
    env.run({"1@s": live(51)})
    assert env.records() == {}


def test_50_unfinished_starts_tracking_with_expected_minus_5(tmp_path):
    env = Env(tmp_path)
    env.run({"1@s": live(50)})
    r = env.records()["1"]
    assert (r["current_unfinished"], r["expected_unfinished"], r["stagger_count"]) == (50, 45, 0)


def test_drop_of_5_resets_counter_and_moves_expected(tmp_path):
    env = Env(tmp_path)
    env.run({"1@s": live(50)})
    env.run({"1@s": live(50)})
    assert env.records()["1"]["stagger_count"] == 1
    env.run({"1@s": live(45)})
    r = env.records()["1"]
    assert (r["stagger_count"], r["expected_unfinished"], r["current_unfinished"]) == (0, 40, 45)


def test_smaller_drop_or_no_change_increments(tmp_path):
    env = Env(tmp_path)
    env.run({"1@s": live(50)})
    env.run({"1@s": live(46)})
    env.run({"1@s": live(46)})
    assert env.records()["1"]["stagger_count"] == 2


def test_third_stalled_run_removes_once_with_job_id_and_drops_record(tmp_path, caplog):
    env = Env(tmp_path)
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            env.run({"1@s": live(50)})
            assert env.removed == []
        env.run({"1@s": live(50)})
    assert env.removed == ["1@s"]
    assert env.records() == {}
    removal = [r.getMessage() for r in caplog.records if "removed for stalling" in r.getMessage()]
    assert len(removal) == 1
    assert removal[0].startswith("submission 1 has been removed for stalling")
    assert "jobsub_job_id=1@s" in removal[0] and "unfinished=50" in removal[0]
    assert not any(hasattr(r, "alert") for r in caplog.records)  # logged only, no mail


def test_failed_removal_keeps_record_and_retries(tmp_path):
    env = Env(tmp_path)
    env.remove_result = False
    for _ in range(5):
        env.run({"1@s": live(50)})
    assert env.removed == ["1@s", "1@s"]
    assert "1" in env.records()


def test_failed_node_counts_as_progress(tmp_path):
    env = Env(tmp_path)
    env.run({"1@s": live(50)})
    env.run({"1@s": live(50)})
    env.run({"1@s": live(45)})  # e.g. a node moved into Failed
    assert env.records()["1"]["stagger_count"] == 0


def test_held_jobs_are_not_exempt(tmp_path):
    env = Env(tmp_path)
    sub = entry(1, status="Held")
    for _ in range(4):
        env.run({"1@s": live(50)}, [sub])
    assert env.removed == ["1@s"]


def test_record_dropped_when_finished_or_gone(tmp_path):
    env = Env(tmp_path)
    env.run({"1@s": live(50), "2@s": live(40)}, [entry(1), entry(2)])
    env.run({"1@s": FINISHED}, [entry(1)])
    assert env.records() == {}


def test_record_kept_when_count_rises_above_50(tmp_path):
    env = Env(tmp_path)
    env.run({"1@s": live(50)})
    env.run({"1@s": live(60)})
    assert env.records()["1"]["stagger_count"] == 1


def test_condor_q_error_changes_nothing(tmp_path):
    env = Env(tmp_path)
    env.run({"1@s": live(50)})
    before = env.records()
    env.run({"1@s": Progress("error")})
    assert env.records() == before


def test_dry_run_never_removes_and_leaves_records_alone(tmp_path, caplog):
    env = Env(tmp_path)
    for _ in range(3):
        env.run({"1@s": live(50)})
    before = env.records()
    with caplog.at_level(logging.WARNING):
        env.run({"1@s": live(50)}, dry_run=True)
    assert env.removed == []
    assert env.records() == before
    assert any("would condor_rm" in r.getMessage() for r in caplog.records)


def test_no_cache_dir_is_a_silent_noop(tmp_path, caplog):
    env = Env(tmp_path)
    env.cfg["state_file"] = None
    with caplog.at_level(logging.WARNING):
        for _ in range(5):
            env.run({"1@s": live(50)})
    assert env.removed == []
    assert caplog.records == []


def test_malformed_cache_file_is_tolerated(tmp_path):
    (tmp_path / "state.json").write_text('{"stragglers": {"1": "junk"}}')
    env = Env(tmp_path)
    env.run({"1@s": live(50)})
    assert env.records()["1"]["stagger_count"] == 0


def test_outside_window_submission_warns_and_is_not_tracked(tmp_path, caplog):
    env = Env(tmp_path)
    with caplog.at_level(logging.WARNING):
        env.run({"1@s": live(10)}, [entry(1, outside_window=True)])
    assert env.records() == {}
    assert any("outside the 72h window" in r.getMessage() for r in caplog.records)


def test_removed_submission_no_longer_blocks_recovery_gate(tmp_path):
    env = Env(tmp_path)
    removed_dag = Progress("finished", 40.0, 30)  # JobStatus=3 after condor_rm
    assert CampaignSnapshot(env.cfg, [dict(entry(1), status="Located")], lambda e, j: removed_dag).any_still_running() is False


def test_a_failed_removal_is_a_straggler_failure(tmp_path, caplog):
    env = Env(tmp_path)
    env.remove_result = False
    env.run({"1@s": live(10)})
    for _ in range(4):
        env.run({"1@s": live(10)})

    assert set(failure_modes(caplog)) == {"straggler_failed"}


# When no recovery follows, a stalled Submission is never removed: its inputs
# would be lost for good. The operator is told instead.

from datetime import datetime, timedelta

T0 = datetime(2026, 12, 7, 10, 0, 0)


def hours(n):
    return T0 + timedelta(hours=n)


def test_without_a_recovery_to_follow_a_stalled_submission_is_never_removed(tmp_path):
    env = Env(tmp_path)
    for n in range(8):
        env.run({"1@s": live(45)}, may_remove=False, now=hours(n))
    assert env.removed == []
    assert env.records()["1"]["stagger_count"] == 7


def stalled_details(caplog):
    return [r.detail for r in caplog.records if getattr(r, "failure", None) == "stalled_jobs"]


def test_without_a_recovery_to_follow_the_sixth_stalled_run_is_one_stalled_jobs_failure(tmp_path, caplog):
    env = Env(tmp_path)
    with caplog.at_level(logging.INFO):
        for n in range(6):
            env.run({"1@s": live(45)}, may_remove=False, now=hours(n))
        assert failure_modes(caplog) == []
        env.run({"1@s": live(45)}, may_remove=False, now=hours(6))
        env.run({"1@s": live(45)}, may_remove=False, now=hours(7))
    assert failure_modes(caplog) == ["stalled_jobs"]
    noted = [r for r in caplog.records if getattr(r, "failure", None) == "stalled_jobs"]
    assert noted[0].submission_id == 1


def test_the_stalled_jobs_detail_names_the_hours_without_progress_and_asks_to_stop(tmp_path, caplog):
    env = Env(tmp_path)
    with caplog.at_level(logging.INFO):
        env.run({"1@s": live(50)}, may_remove=False, now=hours(0))
        env.run({"1@s": live(45)}, may_remove=False, now=hours(1))  # progress
        for n in range(2, 8):
            env.run({"1@s": live(45)}, may_remove=False, now=hours(n))
    assert stalled_details(caplog) == [
        "submission 1: 45 job(s) with no progress for the last 6 hour(s), outputs 99.0% complete. Stop the submission?"
    ]
    assert "straggler" not in stalled_details(caplog)[0].lower()


def test_the_stalled_jobs_failure_is_noted_only_once_per_submission(tmp_path, caplog):
    env = Env(tmp_path)
    with caplog.at_level(logging.INFO):
        for n in range(7):
            env.run({"1@s": live(45)}, may_remove=False, now=hours(n))
        env.run({"1@s": live(40)}, may_remove=False, now=hours(7))  # progress
        for n in range(8, 16):
            env.run({"1@s": live(40)}, may_remove=False, now=hours(n))
    assert failure_modes(caplog) == ["stalled_jobs"]


def test_a_record_from_before_last_progress_was_kept_counts_from_first_tracked(tmp_path, caplog):
    (tmp_path / "state.json").write_text(json.dumps({"stragglers": {"1": {
        "current_unfinished": 45, "expected_unfinished": 40, "stagger_count": 5,
        "first_tracked": hours(0).isoformat(timespec="seconds"), "updated": hours(5).isoformat(timespec="seconds"),
    }}}))
    env = Env(tmp_path)
    with caplog.at_level(logging.INFO):
        env.run({"1@s": live(45)}, may_remove=False, now=hours(7))
    assert "for the last 7 hour(s)" in stalled_details(caplog)[0]


def test_with_a_recovery_to_follow_a_stall_is_not_a_stalled_jobs_failure(tmp_path, caplog):
    env = Env(tmp_path)
    with caplog.at_level(logging.INFO):
        for n in range(3):
            env.run({"1@s": live(45)}, now=hours(n))
    assert failure_modes(caplog) == []


def test_without_a_recovery_to_follow_one_finished_job_is_progress(tmp_path, caplog):
    env = Env(tmp_path)
    with caplog.at_level(logging.INFO):
        env.run({"1@s": live(45)}, may_remove=False, now=hours(0))
        env.run({"1@s": live(45)}, may_remove=False, now=hours(1))
        env.run({"1@s": live(44)}, may_remove=False, now=hours(2))
    assert env.records()["1"]["stagger_count"] == 0
    assert failure_modes(caplog) == []


def test_without_a_recovery_to_follow_a_slow_tail_of_a_few_jobs_is_never_reported(tmp_path, caplog):
    env = Env(tmp_path)
    with caplog.at_level(logging.INFO):
        for n, unfinished in enumerate([4, 3, 2, 1]):
            env.run({"1@s": live(unfinished)}, may_remove=False, now=hours(n))
    assert failure_modes(caplog) == []


def stall_six_runs(env, completion):
    for n in range(7):
        env.run({"1@s": live(45)}, may_remove=False, now=hours(n), completion=completion)


def test_the_output_completion_is_read_only_for_the_mail(tmp_path, caplog):
    env = Env(tmp_path)
    reads = []
    with caplog.at_level(logging.INFO):
        stall_six_runs(env, lambda: reads.append(1) or 50.0)
    assert reads == [1]
    assert "outputs 50.0% complete" in stalled_details(caplog)[0]


@pytest.mark.parametrize("completion", [lambda: None, lambda: (_ for _ in ()).throw(RuntimeError("SAM down"))])
def test_the_mail_goes_out_without_a_completion_it_cannot_read(tmp_path, caplog, completion):
    env = Env(tmp_path)
    with caplog.at_level(logging.INFO):
        stall_six_runs(env, completion)
    assert stalled_details(caplog) == [
        "submission 1: 45 job(s) with no progress for the last 6 hour(s). Stop the submission?"
    ]


@pytest.mark.parametrize("completion, question", [
    (98.0, "Stop the submission?"), (99.4, "Stop the submission?"),
    (97.9, "Resubmit with higher resources?"), (40.0, "Resubmit with higher resources?"),
])
def test_the_mail_asks_to_stop_at_or_above_the_recovery_threshold_else_to_resubmit(tmp_path, caplog, completion, question):
    env = Env(tmp_path)
    with caplog.at_level(logging.INFO):
        stall_six_runs(env, lambda: completion)
    assert stalled_details(caplog)[0].endswith(f"% complete. {question}")
