"""The split counter (last_split, max_splits) and slice submission; see
docs/adr/0042-one-writer-for-the-split-counter.md."""

import splits_accounting as sa
import state
from helpers import failure_modes, make_cfg, make_submissions, sub
from poms_session import LaunchFailed


def cfg_at(tmp_path, **overrides):
    return make_cfg(cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), **overrides)


class Session:
    """submit_next_slice() answers from `results`; an exception in it is raised."""

    def __init__(self, results=(), submissions=(), stage=None):
        self.results, self.submissions, self.stage = iter(results), list(submissions), stage or {}
        self.subgroups = []

    def set_subgroup(self, use_pro):
        self.subgroups.append(use_pro)

    def submit_next_slice(self):
        result = next(self.results)
        if isinstance(result, Exception):
            raise result
        return result

    def get_progress(self):
        return self.submissions

    def get_stage_params(self):
        return self.stage


class Sam:
    def __init__(self, files=None, error=None):
        self.files, self.error = files, error

    def countFiles(self, defname=None):
        if self.error:
            raise self.error
        return self.files


# --- plan ---

def test_plan_is_the_snapshot_slice_plan():
    assert sa.plan(make_cfg(role="production"), Session()) == [True]
    assert sa.plan(make_cfg(), Session(submissions=make_submissions(sub(1)))) == []


# --- submit ---

def test_submit_counts_each_launched_slice_in_cfg_and_the_state_file(tmp_path):
    cfg = cfg_at(tmp_path, last_split=1)
    session = Session(["11", "12"])

    assert sa.submit(cfg, session, [True, False]) == sa.SUBMITTED

    assert session.subgroups == [True, False]
    assert cfg["last_split"] == 3
    assert state.read(cfg, "last_split") == 3


def test_submit_stops_on_exhausted_without_counting(tmp_path):
    cfg = cfg_at(tmp_path)

    assert sa.submit(cfg, Session(["11", None, "13"]), [True, False, False]) == sa.EXHAUSTED

    assert cfg["last_split"] == 1
    assert state.read(cfg, "last_split") == 1


def test_submit_stops_on_a_failed_launch_without_counting_it(tmp_path, caplog):
    cfg = cfg_at(tmp_path)

    assert sa.submit(cfg, Session([LaunchFailed("submission 77 is LaunchFailed")]), [True]) == sa.LAUNCH_FAILED

    assert cfg["last_split"] == 0
    assert state.read(cfg, "last_split") is None
    assert failure_modes(caplog) == ["launch_failed"]


# --- mark_exhausted ---

def test_mark_exhausted_leaves_no_splits_and_persists_it(tmp_path):
    cfg = cfg_at(tmp_path, last_split=3, max_splits=7)

    sa.mark_exhausted(cfg)

    assert cfg["max_splits"] == 3
    assert state.read(cfg, "max_splits") == 3
    assert sa.no_splits_left(cfg)


# --- restart_for ---

def test_restart_for_resets_last_split_and_sizes_max_splits_from_the_dataset(tmp_path, monkeypatch):
    monkeypatch.setattr(sa.sam_client, "get_sam_client", lambda experiment: Sam(files=25000))
    cfg = cfg_at(tmp_path, last_split=5, max_splits=5)

    sa.restart_for(cfg, Session(stage={"cs_split_type": "nfiles(10000)"}), "recovery_ds")

    assert (cfg["last_split"], cfg["max_splits"]) == (0, 3)
    assert (state.read(cfg, "last_split"), state.read(cfg, "max_splits")) == (0, 3)


def test_restart_for_keeps_max_splits_when_the_split_is_not_nfiles(tmp_path):
    cfg = cfg_at(tmp_path, last_split=5, max_splits=5)

    sa.restart_for(cfg, Session(stage={"cs_split_type": "new(window=3h)"}), "recovery_ds")

    assert (cfg["last_split"], cfg["max_splits"]) == (0, 5)
    assert state.read(cfg, "max_splits") is None


def test_restart_for_keeps_max_splits_and_logs_a_sam_error_when_counting_fails(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(sa.sam_client, "get_sam_client", lambda experiment: Sam(error=OSError("SAM down")))
    cfg = cfg_at(tmp_path, last_split=5, max_splits=5)

    sa.restart_for(cfg, Session(stage={"cs_split_type": "nfiles(10000)"}), "recovery_ds")

    assert (cfg["last_split"], cfg["max_splits"]) == (0, 5)
    assert failure_modes(caplog) == ["sam_error"]
