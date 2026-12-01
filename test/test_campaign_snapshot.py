"""CampaignSnapshot: one reading of the stage's Submissions and condor_q per
run; docs/adr/0021."""

from campaign_snapshot import CampaignSnapshot
from condor_progress import Progress
from helpers import make_cfg

LIVE = Progress("live", 10.0)
ERROR = Progress("error")


def entry(submission_id, status="Running", jobsub_job_id=None):
    return {
        "submission_id": submission_id, "status": status, "subgroup": None,
        "jobsub_job_id": jobsub_job_id if jobsub_job_id is not None else f"{submission_id}@s",
    }


class FakeSession:
    def __init__(self, submissions):
        self.reads = 0
        self._submissions = submissions

    def get_progress(self):
        self.reads += 1
        return self._submissions


def test_reads_poms_once_and_condor_once_per_submission_across_every_question(tmp_path):
    queried = []
    cfg = make_cfg(
        do_cleanup=True, last_split=5, max_splits=5, cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"),
    )
    session = FakeSession([entry(1, "Completed"), entry(2, "Completed")])
    snapshot = CampaignSnapshot.take(cfg, session, lambda e, j: queried.append(j) or Progress("finished", 100.0))

    snapshot.cleanup_ready()
    snapshot.any_still_running()
    snapshot.recovery_ready()
    snapshot.slices_to_plan()
    snapshot.record_stuck()

    assert session.reads == 1
    assert queried == ["1@s", "2@s"]


def test_condor_q_is_not_queried_until_a_question_needs_it():
    queried = []
    cfg = make_cfg(last_split=5, max_splits=5)
    snapshot = CampaignSnapshot(cfg, [entry(1)], lambda e, j: queried.append(j) or LIVE)

    assert snapshot.slices_to_plan() == []  # no splits left

    assert queried == []


def test_condor_q_error_stops_querying_and_flags_the_snapshot():
    queried = []

    def lookup(e, j):
        queried.append(j)
        return ERROR

    snapshot = CampaignSnapshot(make_cfg(), [entry(1), entry(2)], lookup)

    assert snapshot.condor_error is True
    assert queried == ["1@s"]


def test_entries_pair_each_submission_with_its_progress():
    snapshot = CampaignSnapshot(make_cfg(), [entry(1), entry(2)], lambda e, j: LIVE)

    assert [(s["submission_id"], p) for s, p in snapshot.entries()] == [(1, LIVE), (2, LIVE)]


def test_record_stuck_does_nothing_when_no_splits_are_left(tmp_path):
    cfg = make_cfg(last_split=5, max_splits=5, cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"))
    snapshot = CampaignSnapshot(cfg, [entry(1, "Held")], lambda e, j: Progress("no_data"))

    snapshot.record_stuck()

    assert not list(tmp_path.glob("state*.json"))


# --- output_expected: a real Submission is past half way ---

def expected(entries_and_progress, **cfg):
    by_job = {e["jobsub_job_id"]: p for e, p in entries_and_progress}
    snapshot = CampaignSnapshot(
        make_cfg(**cfg), [e for e, _ in entries_and_progress], lambda experiment, job: by_job[job],
    )
    return snapshot.output_expected()


def real(submission_id, subgroup="pro"):
    return {**entry(submission_id), "subgroup": subgroup}


def test_a_submission_past_half_way_means_outputs_exist():
    assert expected([(real(1), Progress("live", 50.0))]) is True
    assert expected([(real(1), Progress("live", 49.9))]) is False


def test_a_finished_submission_means_outputs_exist():
    assert expected([(real(1), Progress("finished", 100.0))]) is True


def test_a_test_submission_does_not_count():
    assert expected([(real(1, subgroup="test"), Progress("live", 90.0))]) is False
    assert expected([(real(1, subgroup="test"), Progress("finished", 100.0)), (real(2), Progress("live", 10.0))]) is False


def test_no_data_or_a_condor_q_error_means_not_yet():
    assert expected([(real(1), Progress("no_data"))]) is False
    assert expected([(real(1), ERROR), (real(2), Progress("live", 90.0))]) is False


def test_a_handled_recovery_is_logged_without_a_path(tmp_path, caplog):
    import logging
    import state

    caplog.set_level(logging.INFO)
    cfg = make_cfg(
        do_recovery=True, last_split=5, max_splits=5, cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"),
    )
    state.write(cfg, "recovery_handled", True)

    assert CampaignSnapshot(cfg, [entry(1)], lambda *a: Progress("finished", 100.0)).recovery_ready() is False

    assert [r.getMessage() for r in caplog.records if r.getMessage().startswith("recovery")] == ["recovery: already handled"]
