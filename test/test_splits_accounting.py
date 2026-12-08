"""The split counter (last_split, max_splits) and slice submission; see
docs/adr/0042-one-writer-for-the-split-counter.md."""

import splits_accounting as sa
import state
from helpers import failure_modes, make_cfg, make_submissions, sub
from poms_session import LaunchFailed


def cfg_at(tmp_path, **overrides):
    return make_cfg(cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), **overrides)


class Session:
    """Acts like POMS: every launch_jobs call raises cs_last_split by one, a
    failed one too. submit_next_slice() answers from `results`; an exception
    in it is raised. `stage` holds the stage params, cs_last_split included."""

    def __init__(self, results=(), submissions=(), stage=None, set_fails=False):
        self.results, self.submissions = iter(results), list(submissions)
        self.stage = {"cs_last_split": None, **(stage or {})}
        self.subgroups, self.set_calls, self.set_fails = [], [], set_fails

    def set_subgroup(self, use_pro):
        self.subgroups.append(use_pro)

    def submit_next_slice(self):
        result = next(self.results)
        if result is not None:
            self.stage["cs_last_split"] = (self.stage["cs_last_split"] or 0) + 1
        if isinstance(result, Exception):
            raise result
        return result

    def get_progress(self):
        return self.submissions

    def get_stage_params(self):
        return self.stage

    def get_last_split(self):
        return self.stage["cs_last_split"] or 0

    def set_last_split(self, value):
        self.set_calls.append(value)
        if self.set_fails:
            raise RuntimeError("update_campaign_stage failed: HTTP status 500")
        self.stage["cs_last_split"] = value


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
    cfg = cfg_at(tmp_path, last_split=0)
    session = Session(["11", "12"], stage={"cs_last_split": 1})

    assert sa.submit(cfg, session, [True, False]) == sa.SUBMITTED

    assert session.subgroups == [True, False]
    assert cfg["last_split"] == 3
    assert state.read(cfg, "last_split") == 3


def test_submit_stops_on_exhausted_without_counting(tmp_path):
    cfg = cfg_at(tmp_path)

    assert sa.submit(cfg, Session(["11", None, "13"]), [True, False, False]) == sa.EXHAUSTED

    assert cfg["last_split"] == 1
    assert state.read(cfg, "last_split") == 1


def test_a_failed_launch_sets_the_poms_last_split_back_so_the_next_run_retries_the_batch(tmp_path, caplog):
    cfg = cfg_at(tmp_path)
    session = Session(["11", LaunchFailed("submission 77 is LaunchFailed"), "13"], stage={"cs_last_split": 4})

    assert sa.submit(cfg, session, [True, False, False]) == sa.LAUNCH_FAILED

    assert session.set_calls == [5]
    assert session.stage["cs_last_split"] == 5
    assert cfg["last_split"] == 5
    assert state.read(cfg, "last_split") == 5
    assert failure_modes(caplog) == ["launch_failed"]


def test_a_failed_set_back_is_logged_and_the_count_follows_poms(tmp_path, caplog):
    cfg = cfg_at(tmp_path)
    session = Session([LaunchFailed("submission 77 is LaunchFailed")], stage={"cs_last_split": 4}, set_fails=True)

    assert sa.submit(cfg, session, [True]) == sa.LAUNCH_FAILED

    assert cfg["last_split"] == 5
    assert state.read(cfg, "last_split") == 5
    assert failure_modes(caplog) == ["launch_failed", "launch_failed"]
    assert "could not set the last split back to 4" in caplog.text


def test_submit_counts_from_the_poms_value_read_before_each_launch(tmp_path):
    cfg = cfg_at(tmp_path, last_split=2)
    session = Session(["11"], stage={"cs_last_split": 6})

    sa.submit(cfg, session, [True])

    assert cfg["last_split"] == 7


# --- sync ---

def test_sync_takes_the_last_split_from_poms(tmp_path):
    cfg = cfg_at(tmp_path, last_split=2)

    sa.sync(cfg, Session(stage={"cs_last_split": 6}))

    assert cfg["last_split"] == 6
    assert state.read(cfg, "last_split") == 6


def test_sync_reads_a_last_split_of_none_as_zero(tmp_path):
    cfg = cfg_at(tmp_path, last_split=2)

    sa.sync(cfg, Session())

    assert cfg["last_split"] == 0
    assert state.read(cfg, "last_split") == 0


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
