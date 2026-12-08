import subprocess
import sys
import types

import pytest

import condor_progress as recovery_condor_progress
import state
import recovery
from campaign_snapshot import CampaignSnapshot
from helpers import alert_events, failure_modes, make_cfg
from recovery import evaluate_and_run_recovery, run_recovery_script


def fake_run(stdout="", returncode=0, exc=None):
    def run(*args, **kwargs):
        if exc is not None:
            raise exc
        return subprocess.CompletedProcess(args, returncode, stdout=stdout, stderr="stderr text")
    return run


# --- run_recovery_script ---

def test_run_recovery_script_returns_dataset_name(monkeypatch):
    monkeypatch.setattr(recovery.subprocess, "run", fake_run("0.5000\n0.98\nmy_recovery_dataset\n"))

    assert run_recovery_script("input_ds", "campaign", "/tmp/prestage.log", ["out_a"]) == (0.5, 0.98, "my_recovery_dataset")


def test_run_recovery_script_returns_none_when_not_needed(monkeypatch):
    monkeypatch.setattr(recovery.subprocess, "run", fake_run("0.9900\n0.98\nNO_RECOVERY_NEEDED\n"))

    assert run_recovery_script("input_ds", "campaign", "/tmp/prestage.log", ["out_a"]) == (0.99, 0.98, None)


def test_run_recovery_script_returns_none_ratio_when_input_dataset_empty(monkeypatch):
    monkeypatch.setattr(recovery.subprocess, "run", fake_run("N/A\n0.98\nNO_RECOVERY_NEEDED\n"))

    assert run_recovery_script("input_ds", "campaign", "/tmp/prestage.log", ["out_a"]) == (None, 0.98, None)


def test_run_recovery_script_raises_on_nonzero_exit(monkeypatch):
    monkeypatch.setattr(recovery.subprocess, "run", fake_run("", returncode=2))

    with pytest.raises(RuntimeError, match="stderr text"):
        run_recovery_script("input_ds", "campaign", "/tmp/prestage.log", ["out_a"])


def test_run_recovery_script_passes_output_names_as_arguments(monkeypatch):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="0.5000\n0.98\nds\n", stderr="")

    monkeypatch.setattr(recovery.subprocess, "run", run)

    run_recovery_script("input_ds", "campaign", "/tmp/prestage.log", ["out_a", "out_b"])

    assert calls == [[recovery.RECOVERY_SCRIPT, "input_ds", "campaign", "/tmp/prestage.log", "out_a", "out_b"]]


class FakeSession:
    def __init__(self, progress=None, stage=None, submit_result="new-id"):
        self.campaign_stage_id = 42
        self._progress = progress if progress is not None else []
        self._stage = stage or {"dataset": "input_dataset"}
        self._submit_result = submit_result
        self.calls = []

    def get_progress(self):
        return self._progress

    def get_stage_params(self):
        return self._stage

    def get_launch_command(self):
        return None

    def set_recovery_input_dataset(self, dataset_name):
        self.calls.append(("set_recovery_input_dataset", dataset_name))

    def set_input_dataset(self, dataset_name):
        self.calls.append(("set_input_dataset", dataset_name))

    def set_subgroup(self, use_pro):
        self.calls.append(("set_subgroup", use_pro))

    def submit_next_slice(self):
        self.calls.append(("submit_next_slice",))
        return self._submit_result


def make_config_file(tmp_path, last_split=3):
    config_path = tmp_path / "config.ini"
    config_path.write_text("[decision]\nmax_splits = 5\ndo_recovery = 1\n")
    return config_path


def handled(tmp_path):
    import state
    return state.read({"state_file": str(tmp_path / "state.json")}, "recovery_handled", False)


def persisted_last_split(tmp_path):
    import state
    return state.read({"state_file": str(tmp_path / "state.json")}, "last_split")


def recorded_outputs(tmp_path):
    import state
    return state.read({"state_file": str(tmp_path / "state.json")}, "output_definitions")


RECORDED = [{"name": "ds_reco1", "depth": 1}, {"name": "ds_caf", "depth": 1}, {"name": "ds_ana", "depth": 2}]


def record_outputs(tmp_path, entries=RECORDED):
    import state
    state.write({"state_file": str(tmp_path / "state.json")}, "output_definitions", entries)


@pytest.fixture(autouse=True)
def stub_poms_client(monkeypatch):
    # poms_auto_submit imports poms_client_bootstrap/poms_session at module
    # load; recovery.py's lazy `from poms_auto_submit import ...` needs the
    # module importable without real CVMFS/poms_client present.
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())


def test_recovery_script_failure_does_not_persist_handled(tmp_path, monkeypatch):
    config_path = make_config_file(tmp_path)
    cfg = make_cfg(
        config_path=str(config_path),
        cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), campaign_name="test_campaign",
    )
    session = FakeSession(progress=[{"submission_id": 1, "status": "Completed"}])
    record_outputs(tmp_path)
    monkeypatch.setattr(recovery, "run_recovery_script", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))

    assert evaluate_and_run_recovery(cfg, session) == "recovery_script_failed"
    assert session.calls == []
    assert not handled(tmp_path)


def test_failure_to_infer_output_definitions_is_retried_not_handled(tmp_path, monkeypatch, caplog):
    cfg = make_cfg(cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), campaign_name="test_campaign")
    session = FakeSession(progress=[{"submission_id": 1, "status": "Completed"}])
    script_calls = []
    monkeypatch.setattr(recovery, "run_recovery_script", lambda *a, **kw: script_calls.append(a))

    assert evaluate_and_run_recovery(cfg, session) == "output_definitions_failed"
    assert script_calls == []
    assert session.calls == []
    assert not handled(tmp_path)
    assert "will retry next run" in caplog.text


def test_recorded_definitions_need_no_sam_client(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "samweb_client", None)  # importing it raises
    cfg = make_cfg(cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), campaign_name="test_campaign")
    record_outputs(tmp_path)
    monkeypatch.setattr(recovery, "run_recovery_script", lambda *a, **kw: (0.99, 0.98, None))

    assert evaluate_and_run_recovery(cfg, FakeSession()) == "no_recovery_needed"


def test_no_depth_one_definition_is_retried_not_handled(tmp_path, monkeypatch):
    cfg = make_cfg(cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), campaign_name="test_campaign")
    record_outputs(tmp_path, [{"name": "ds_ana", "depth": 2}])
    script_calls = []
    monkeypatch.setattr(recovery, "run_recovery_script", lambda *a, **kw: script_calls.append(a))

    assert evaluate_and_run_recovery(cfg, FakeSession()) == "output_definitions_failed"
    assert script_calls == []
    assert not handled(tmp_path)


def test_recovery_never_infers_when_nothing_is_recorded(tmp_path, monkeypatch):
    cfg = make_cfg(cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), campaign_name="test_campaign")
    session = FakeSession()
    session.get_launch_command = lambda: pytest.fail("recovery must not infer")
    session.get_launch_source = lambda: pytest.fail("recovery must not infer")
    monkeypatch.setattr(recovery, "run_recovery_script", lambda *a, **kw: pytest.fail("no script without definitions"))

    assert evaluate_and_run_recovery(cfg, session) == "output_definitions_failed"
    assert recorded_outputs(tmp_path) is None
    assert not handled(tmp_path)


def test_recorded_flat_list_counts_as_nothing_recorded_for_recovery(tmp_path, monkeypatch, caplog):
    cfg = make_cfg(cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), campaign_name="test_campaign")
    record_outputs(tmp_path, ["ds_reco1"])
    monkeypatch.setattr(recovery, "run_recovery_script", lambda *a, **kw: pytest.fail("no script without definitions"))

    assert evaluate_and_run_recovery(cfg, FakeSession()) == "output_definitions_failed"
    assert not handled(tmp_path)
    assert "will retry next run" in caplog.text


def test_no_recovery_needed(tmp_path, monkeypatch):
    config_path = make_config_file(tmp_path)
    cfg = make_cfg(
        config_path=str(config_path),
        cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), campaign_name="test_campaign",
    )
    session = FakeSession(progress=[{"submission_id": 1, "status": "Located"}])
    record_outputs(tmp_path)
    monkeypatch.setattr(recovery, "run_recovery_script", lambda *a, **kw: (0.99, 0.98, None))

    assert evaluate_and_run_recovery(cfg, session) == "no_recovery_needed"
    assert session.calls == []
    assert handled(tmp_path)
    assert "do_recovery = 1" in config_path.read_text()


def test_recovery_submitted_resets_and_persists_last_split(tmp_path, monkeypatch):
    config_path = make_config_file(tmp_path, last_split=5)
    cfg = make_cfg(
        config_path=str(config_path), last_split=5,
        cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), campaign_name="test_campaign",
    )
    session = FakeSession(
        progress=[{"submission_id": 1, "status": "Completed", "jobsub_job_id": None}],
        submit_result="new-sub-id",
    )
    record_outputs(tmp_path)
    calls = []

    def fake_script(input_dataset, campaign_name, prestage_log, output_names):
        calls.append((input_dataset, campaign_name, prestage_log, output_names))
        return 0.5, 0.98, "recovery_dataset_name"

    monkeypatch.setattr(recovery, "run_recovery_script", fake_script)

    result = evaluate_and_run_recovery(cfg, session)

    assert result == "recovery_submitted"
    assert session.calls == [
        ("set_recovery_input_dataset", "recovery_dataset_name"),
        ("set_subgroup", True),
        ("submit_next_slice",),
    ]
    assert cfg["last_split"] == 1
    assert persisted_last_split(tmp_path) == 1
    assert handled(tmp_path)
    assert "do_recovery = 1" in config_path.read_text()
    (input_dataset, campaign_name, prestage_log, output_names), = calls
    assert input_dataset == "test_dataset"
    assert campaign_name == "test_campaign"
    assert prestage_log == str(tmp_path / "recovery_42_prestage.log")
    assert output_names == ["ds_reco1", "ds_caf"]
    assert recorded_outputs(tmp_path) == RECORDED



def test_recovery_plan_failed_after_the_switch_is_still_handled(tmp_path, monkeypatch):
    # The switch is the commit point: POMS already reads the Recovery Dataset,
    # so the ordinary next run submits its slices and recovery never reruns.
    config_path = make_config_file(tmp_path, last_split=5)
    cfg = make_cfg(
        config_path=str(config_path), last_split=5,
        cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), campaign_name="test_campaign",
    )
    session = FakeSession(
        progress=[{"submission_id": 1, "status": "Completed", "jobsub_job_id": None}],
    )

    record_outputs(tmp_path)

    def raise_get_progress_after_switch():
        raise RuntimeError("expired token")

    monkeypatch.setattr(recovery, "run_recovery_script", lambda *a, **kw: (0.5, 0.98, "recovery_dataset_name"))
    original_set_recovery = session.set_recovery_input_dataset

    def set_recovery_and_break_progress(dataset_name):
        original_set_recovery(dataset_name)
        session.get_progress = raise_get_progress_after_switch

    session.set_recovery_input_dataset = set_recovery_and_break_progress

    result = evaluate_and_run_recovery(cfg, session)

    assert result == "recovery_plan_failed"
    assert session.calls == [("set_recovery_input_dataset", "recovery_dataset_name")]
    assert handled(tmp_path)
    assert cfg["last_split"] == 0
    assert persisted_last_split(tmp_path) == 0


def test_recovery_submit_failed_still_persists_handled(tmp_path, monkeypatch):
    config_path = make_config_file(tmp_path, last_split=5)
    cfg = make_cfg(
        config_path=str(config_path), last_split=5,
        cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), campaign_name="test_campaign",
    )
    session = FakeSession(
        progress=[{"submission_id": 1, "status": "Completed", "jobsub_job_id": None}],
        submit_result=None,
    )
    record_outputs(tmp_path)
    monkeypatch.setattr(recovery, "run_recovery_script", lambda *a, **kw: (0.5, 0.98, "recovery_dataset_name"))

    result = evaluate_and_run_recovery(cfg, session)

    assert result == "recovery_submit_failed"
    assert handled(tmp_path)
    assert "do_recovery = 1" in config_path.read_text()
    # last_split was reset to 0 (new dataset) but never advanced to 1 since submit failed
    assert cfg["last_split"] == 0
    assert persisted_last_split(tmp_path) == 0


def test_any_still_running_true_for_live_dag_at_100_pct():
    from condor_progress import Progress
    from helpers import make_cfg
    subs = [{"submission_id": 1, "status": "Completed", "jobsub_job_id": "1@s"}]
    assert CampaignSnapshot(make_cfg(), subs, lambda e, j: Progress("live", 100.0)).any_still_running() is True


def test_recovery_input_is_the_full_dataset_not_the_stage_slice(tmp_path, monkeypatch):
    cfg = make_cfg(
        cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), campaign_name="test_campaign",
        input_dataset_template="mc_full_caf_sbnd_slice{n}_files10000",
    )
    session = FakeSession(stage={"dataset": "mc_full_caf_sbnd_slice26_files10000"})
    record_outputs(tmp_path)
    inputs = []
    monkeypatch.setattr(recovery, "run_recovery_script", lambda ds, *a: inputs.append(ds) or (0.99, 0.98, None))

    evaluate_and_run_recovery(cfg, session)

    assert inputs == ["mc_full_caf_sbnd"]


def test_recovery_submitted_raises_an_alert(tmp_path, monkeypatch, caplog):
    caplog.set_level("INFO")
    config_path = make_config_file(tmp_path, last_split=5)
    cfg = make_cfg(
        config_path=str(config_path), last_split=5,
        cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), campaign_name="test_campaign",
    )
    session = FakeSession(progress=[{"submission_id": 1, "status": "Completed", "jobsub_job_id": None}], submit_result="new-sub-id")
    record_outputs(tmp_path)
    monkeypatch.setattr(recovery, "run_recovery_script", lambda *a: (0.5, 0.98, "recovery_dataset_name"))

    assert evaluate_and_run_recovery(cfg, session) == "recovery_submitted"

    assert alert_events(caplog) == ["recovery submitted: 1 slice(s) against recovery_dataset_name"]


def _recovery_cfg(tmp_path):
    return make_cfg(
        config_path=str(make_config_file(tmp_path, last_split=5)), last_split=5,
        cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), campaign_name="test_campaign",
    )


@pytest.mark.parametrize("error, mode", [
    (recovery.RecoveryScriptError(5, "samweb create-definition failed"), "sam_error"),
    (recovery.RecoveryScriptError(2, "samweb list failed"), "sam_error"),
    (recovery.RecoveryScriptError(6, "count failed"), "sam_error"),
    (recovery.RecoveryScriptError(1, "usage"), "recovery_failed"),
    (RuntimeError("boom"), "recovery_failed"),
])
def test_a_failed_recovery_script_is_logged_with_its_mode(tmp_path, monkeypatch, caplog, error, mode):
    record_outputs(tmp_path)
    monkeypatch.setattr(recovery, "run_recovery_script", lambda *a, **kw: (_ for _ in ()).throw(error))

    assert evaluate_and_run_recovery(_recovery_cfg(tmp_path), FakeSession()) == "recovery_script_failed"
    assert failure_modes(caplog) == [mode]


def test_missing_output_definitions_are_an_output_definitions_failure(tmp_path, caplog):
    assert evaluate_and_run_recovery(_recovery_cfg(tmp_path), FakeSession()) == "output_definitions_failed"
    assert failure_modes(caplog) == ["output_definitions"]


def test_a_failed_refetch_after_the_dataset_switch_is_a_poms_unavailable_failure(tmp_path, monkeypatch, caplog):
    session = FakeSession(progress=[{"submission_id": 1, "status": "Completed", "jobsub_job_id": None}])
    record_outputs(tmp_path)
    monkeypatch.setattr(recovery, "run_recovery_script", lambda *a, **kw: (0.5, 0.98, "recovery_dataset_name"))

    def break_progress(name):
        session.get_progress = lambda: (_ for _ in ()).throw(RuntimeError("HTTP status: 400"))

    session.set_recovery_input_dataset = break_progress

    assert evaluate_and_run_recovery(_recovery_cfg(tmp_path), session) == "recovery_plan_failed"
    assert failure_modes(caplog) == ["poms_unavailable"]


def test_nothing_launched_after_the_reset_is_a_recovery_failure(tmp_path, monkeypatch, caplog):
    session = FakeSession(progress=[{"submission_id": 1, "status": "Completed", "jobsub_job_id": None}], submit_result=None)
    record_outputs(tmp_path)
    monkeypatch.setattr(recovery, "run_recovery_script", lambda *a, **kw: (0.5, 0.98, "recovery_dataset_name"))

    assert evaluate_and_run_recovery(_recovery_cfg(tmp_path), session) == "recovery_submit_failed"
    assert failure_modes(caplog) == ["recovery_failed"]


def test_a_failed_launch_after_the_reset_is_a_failed_recovery_submit_logged_once(tmp_path, monkeypatch, caplog):
    from poms_session import LaunchFailed

    session = FakeSession(progress=[{"submission_id": 1, "status": "Completed", "jobsub_job_id": None}])
    session.submit_next_slice = lambda: (_ for _ in ()).throw(LaunchFailed("submission 77 is LaunchFailed"))
    record_outputs(tmp_path)
    monkeypatch.setattr(recovery, "run_recovery_script", lambda *a, **kw: (0.5, 0.98, "recovery_dataset_name"))

    assert evaluate_and_run_recovery(_recovery_cfg(tmp_path), session) == "recovery_submit_failed"
    assert failure_modes(caplog) == ["launch_failed"]


# --- max_splits from the Recovery Dataset's size ---

class CountingSam:
    def __init__(self, files=None, error=None):
        self.files, self.error, self.asked = files, error, []

    def countFiles(self, defname=None):
        self.asked.append(defname)
        if self.error:
            raise self.error
        return self.files


def _recover_with(tmp_path, monkeypatch, split_type, sam):
    session = FakeSession(
        progress=[{"submission_id": 1, "status": "Completed", "jobsub_job_id": None}],
        stage={"dataset": "input_dataset", "cs_split_type": split_type},
    )
    record_outputs(tmp_path)
    monkeypatch.setattr(recovery, "run_recovery_script", lambda *a, **kw: (0.5, 0.98, "recovery_dataset_name"))
    monkeypatch.setattr(recovery.sam_client, "get_sam_client", lambda experiment, sam_=None: sam)
    cfg = _recovery_cfg(tmp_path)
    assert evaluate_and_run_recovery(cfg, session) == "recovery_submitted"
    return cfg


@pytest.mark.parametrize("files, split, expected", [
    (6500, "nfiles(10000)", 1),
    (10000, "nfiles(10000)", 1),
    (10001, "nfiles(10000)", 2),
    (25000, "nfiles(10000)", 3),
    (5, "nfiles(10)", 1),
])
def test_max_splits_becomes_the_number_of_slices_the_recovery_dataset_needs(tmp_path, monkeypatch, files, split, expected):
    sam = CountingSam(files=files)

    cfg = _recover_with(tmp_path, monkeypatch, split, sam)

    assert sam.asked == ["recovery_dataset_name"]
    assert cfg["max_splits"] == expected
    assert state.read(cfg, "max_splits") == expected


def test_max_splits_is_left_alone_for_a_split_type_that_is_not_nfiles(tmp_path, monkeypatch):
    sam = CountingSam(files=100)

    cfg = _recover_with(tmp_path, monkeypatch, "new(window=3h)", sam)

    assert cfg["max_splits"] == 5
    assert state.read(cfg, "max_splits") is None
    assert sam.asked == []


def test_max_splits_is_left_alone_and_a_sam_failure_logged_when_the_files_cannot_be_counted(tmp_path, monkeypatch, caplog):
    cfg = _recover_with(tmp_path, monkeypatch, "nfiles(10000)", CountingSam(error=OSError("SAM down")))

    assert cfg["max_splits"] == 5
    assert state.read(cfg, "max_splits") is None
    assert failure_modes(caplog) == ["sam_error"]


# --- recovery asks for more memory ---

class MemorySession(FakeSession):
    def update_stage_params(self, updates):
        self.calls.append(("update_stage_params", updates))


def _recover_memory(tmp_path, monkeypatch, overrides):
    session = MemorySession(
        progress=[{"submission_id": 1, "status": "Completed", "jobsub_job_id": None}],
        stage={"dataset": "input_dataset", "param_overrides": overrides},
    )
    record_outputs(tmp_path)
    monkeypatch.setattr(recovery, "run_recovery_script", lambda *a, **kw: (0.5, 0.98, "recovery_dataset_name"))
    assert evaluate_and_run_recovery(_recovery_cfg(tmp_path), session) == "recovery_submitted"
    return session


@pytest.mark.parametrize("before, after", [
    ("3GB", "5GB"), ("2GB", "3GB"), ("4GB", "6GB"), ("1GB", "2GB"), ("2.5GB", "4GB"), ("2gb", "3GB"),
    # MB are converted to GB (1024 MB) first, then raised and rounded up in GB.
    ("2501MB", "4GB"), ("2000MB", "3GB"), ("1024MB", "2GB"), ("512MB", "1GB"), ("4096mb", "6GB"),
])
def test_the_recovery_slice_gets_one_and_a_half_times_the_memory_in_whole_gb_rounded_up(tmp_path, monkeypatch, before, after):
    session = _recover_memory(tmp_path, monkeypatch, [["-Osubmit.cpu=", "1"], ["-Osubmit.memory=", before]])

    updates = [c[1] for c in session.calls if c[0] == "update_stage_params"]
    assert updates == [{"-Osubmit.memory=": after}]


def test_the_memory_is_raised_before_the_dataset_switch(tmp_path, monkeypatch):
    session = _recover_memory(tmp_path, monkeypatch, [["-Osubmit.memory=", "3GB"]])

    kinds = [c[0] for c in session.calls]
    assert kinds.index("update_stage_params") < kinds.index("set_recovery_input_dataset") < kinds.index("submit_next_slice")


class FailingSession(MemorySession):
    def __init__(self, fail_memory=False, fail_switch=False, **kwargs):
        super().__init__(**kwargs)
        self.fail_memory, self.fail_switch = fail_memory, fail_switch

    def update_stage_params(self, updates):
        if self.fail_memory:
            raise RuntimeError("update_stage_param_overrides failed")
        super().update_stage_params(updates)

    def set_recovery_input_dataset(self, dataset_name):
        if self.fail_switch:
            raise RuntimeError("update_campaign_stage failed: HTTP status 500")
        super().set_recovery_input_dataset(dataset_name)


def _failing_recovery(tmp_path, monkeypatch, **fail):
    session = FailingSession(
        progress=[{"submission_id": 1, "status": "Completed", "jobsub_job_id": None}],
        stage={"dataset": "input_dataset", "param_overrides": [["-Osubmit.memory=", "4GB"]]}, **fail,
    )
    record_outputs(tmp_path)
    monkeypatch.setattr(recovery, "run_recovery_script", lambda *a, **kw: (0.5, 0.98, "recovery_dataset_name"))
    cfg = _recovery_cfg(tmp_path)
    return cfg, session, evaluate_and_run_recovery(cfg, session)


def test_a_failed_memory_raise_switches_nothing_and_is_retried_next_run(tmp_path, monkeypatch, caplog):
    cfg, session, result = _failing_recovery(tmp_path, monkeypatch, fail_memory=True)

    assert result == "recovery_memory_failed"
    assert session.calls == []
    assert not handled(tmp_path)
    assert persisted_last_split(tmp_path) is None
    assert failure_modes(caplog) == ["recovery_failed"]

    session.fail_memory = False
    assert evaluate_and_run_recovery(cfg, session) == "recovery_submitted"
    assert [c for c in session.calls if c[0] == "update_stage_params"] == [("update_stage_params", {"-Osubmit.memory=": "6GB"})]


def test_a_failed_switch_is_retried_without_raising_the_memory_twice(tmp_path, monkeypatch, caplog):
    cfg, session, result = _failing_recovery(tmp_path, monkeypatch, fail_switch=True)

    assert result == "recovery_switch_failed"
    assert not handled(tmp_path)
    assert persisted_last_split(tmp_path) is None
    assert failure_modes(caplog) == ["recovery_failed"]

    session.fail_switch = False
    assert evaluate_and_run_recovery(cfg, session) == "recovery_submitted"
    assert [c for c in session.calls if c[0] == "update_stage_params"] == [("update_stage_params", {"-Osubmit.memory=": "6GB"})]
    assert ("set_recovery_input_dataset", "recovery_dataset_name") in session.calls
    assert handled(tmp_path)


@pytest.mark.parametrize("overrides", [[], [["-Osubmit.cpu=", "1"]], [["-Osubmit.memory=", "plenty"]], [["-Osubmit.memory=", ""]], [["-Osubmit.memory=", "0GB"]], [["-Osubmit.memory=", "0MB"]]])
def test_the_memory_is_left_alone_when_the_stage_has_none_it_cannot_be_read_or_it_would_not_change(tmp_path, monkeypatch, overrides):
    session = _recover_memory(tmp_path, monkeypatch, overrides)

    assert not any(c[0] == "update_stage_params" for c in session.calls)


def test_run_recovery_script_gets_the_threshold_from_python(monkeypatch):
    envs = []

    def run(args, **kwargs):
        envs.append(kwargs["env"]["RATIO_THRESHOLD"])
        return subprocess.CompletedProcess(args, 0, stdout="0.5000\n0.98\nds\n", stderr="")

    monkeypatch.setattr(recovery.subprocess, "run", run)
    run_recovery_script("input_ds", "campaign", "/tmp/prestage.log", ["out_a"])
    assert envs == [str(recovery.RATIO_THRESHOLD)]


# --- per-slice stages have no split type (docs/adr/0100) ---

def test_with_no_split_type_the_recovery_dataset_is_one_slice(tmp_path, monkeypatch):
    sam = CountingSam(files=12345)

    cfg = _recover_with(tmp_path, monkeypatch, "", sam)

    assert cfg["max_splits"] == 1
    assert state.read(cfg, "max_splits") == 1
    assert sam.asked == []
