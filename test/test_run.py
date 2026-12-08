import logging
import pytest
import sys
import types

import poms_auto_submit as psc
import state
from helpers import alert_events, failure_modes, make_cfg


class RecordingSession:
    campaign_stage_id = 42

    def __init__(self):
        self.calls = []

    def set_input_dataset(self, dataset_name):
        self.calls.append(("set_input_dataset", dataset_name))

    def set_subgroup(self, use_pro):
        self.calls.append(("set_subgroup", use_pro))

    def submit_next_slice(self):
        self.calls.append(("submit_next_slice",))
        return "123"

    def get_stage_params(self):
        return {"dataset": "test_dataset_slice0", "cs_split_type": None}


class RecordingSessionNoMoreSplits(RecordingSession):
    def submit_next_slice(self):
        self.calls.append(("submit_next_slice",))
        return None


class FakeSnapshot:
    def __init__(self, plan, cleanup, recovery, output_expected=False):
        self._plan, self._cleanup, self._recovery = plan, cleanup, recovery
        self._output_expected = output_expected

    def output_expected(self):
        return self._output_expected

    def slices_to_plan(self):
        return list(self._plan)

    # Stage Wrap-up's gates: `cleanup` or `recovery` true means nothing is
    # still running, so the step its cfg flag enables may start.
    def has_submissions(self):
        return True

    def any_still_running(self):
        ready = self._cleanup() if callable(self._cleanup) else self._cleanup
        return not (ready or self._recovery)


def patch_snapshot(monkeypatch, plan=(), cleanup=False, recovery=False, output_expected=False):
    monkeypatch.setattr(
        psc.CampaignSnapshot, "take",
        classmethod(lambda cls, cfg, session, get_condor_progress=None: FakeSnapshot(plan, cleanup, recovery, output_expected)),
    )


def make_config_file(tmp_path, last_split=0, max_splits=5):
    config_path = tmp_path / "config.ini"
    config_path.write_text(f"[decision]\nmax_splits = {max_splits}\n")
    return config_path


def test_run_executes_plan_in_order_and_persists_last_split(monkeypatch, tmp_path):
    config_path = make_config_file(tmp_path)
    recording = RecordingSession()
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: recording)
    patch_snapshot(monkeypatch, plan=[True, False])

    cfg = make_cfg(config_path=str(config_path), cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), last_split=0)
    psc.run(cfg, dry_run=False)

    assert recording.calls == [
        ("set_input_dataset", "test_dataset_slice0"),
        ("set_subgroup", True),
        ("submit_next_slice",),
        ("set_input_dataset", "test_dataset_slice1"),
        ("set_subgroup", False),
        ("submit_next_slice",),
    ]
    assert cfg["last_split"] == 2
    assert state.read(cfg, "last_split") == 2


def test_run_dry_run_does_not_submit_or_persist(monkeypatch, tmp_path):
    config_path = make_config_file(tmp_path)
    recording = RecordingSession()
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: recording)
    patch_snapshot(monkeypatch, plan=[True])

    cfg = make_cfg(config_path=str(config_path), cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), last_split=0)
    psc.run(cfg, dry_run=True)

    assert recording.calls == []
    assert cfg["last_split"] == 0
    assert state.read(cfg, "last_split") is None


def test_run_stops_submitting_when_submit_next_slice_returns_none(monkeypatch, tmp_path):
    # submit_next_slice() returns None when POMS reports the campaign
    # stage's Input Dataset is exhausted -- treat as graceful completion,
    # not an error, and don't attempt any further planned slices this run.
    config_path = make_config_file(tmp_path)
    recording = RecordingSessionNoMoreSplits()
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: recording)
    patch_snapshot(monkeypatch, plan=[True, False], recovery=False)

    cfg = make_cfg(config_path=str(config_path), cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), last_split=0)
    psc.run(cfg, dry_run=False)

    assert recording.calls == [
        ("set_input_dataset", "test_dataset_slice0"),
        ("set_subgroup", True),
        ("submit_next_slice",),
    ]
    assert cfg["last_split"] == 0
    assert state.read(cfg, "last_split") is None


def test_run_calls_recovery_when_submit_next_slice_returns_none(monkeypatch, tmp_path):
    config_path = make_config_file(tmp_path)
    recording = RecordingSessionNoMoreSplits()
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: recording)
    patch_snapshot(monkeypatch, plan=[True], recovery=True)
    calls = []
    monkeypatch.setattr(psc.recovery, "evaluate_and_run_recovery", lambda cfg, session: calls.append((cfg, session)))

    cfg = make_cfg(
        config_path=str(config_path), cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"),
        last_split=2, max_splits=5, do_recovery=True,
    )
    psc.run(cfg, dry_run=False)

    assert len(calls) == 1
    assert calls[0] == (cfg, recording)


def test_poms_running_out_of_splits_leaves_no_splits_for_good(monkeypatch, tmp_path):
    # POMS's "no more splits" is final: max_splits drops to last_split (ADR-0040),
    # so later runs go to Stage Wrap-up instead of asking POMS again.
    config_path = make_config_file(tmp_path)
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: RecordingSessionNoMoreSplits())
    patch_snapshot(monkeypatch, plan=[True])
    wrap_ups = []
    monkeypatch.setattr(psc.stage_wrap_up, "advance", lambda cfg, session, snapshot, dry_run=False: wrap_ups.append(dry_run))

    cfg = make_cfg(
        config_path=str(config_path), cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"),
        last_split=2, max_splits=5,
    )
    psc.run(cfg, dry_run=False)

    assert cfg["max_splits"] == 2 and state.read(cfg, "max_splits") == 2
    assert psc.no_splits_left(cfg)
    assert wrap_ups == [False]


def test_run_does_not_call_recovery_when_not_ready(monkeypatch, tmp_path):
    config_path = make_config_file(tmp_path)
    recording = RecordingSessionNoMoreSplits()
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: recording)
    patch_snapshot(monkeypatch, plan=[True], recovery=False)
    calls = []
    monkeypatch.setattr(psc.recovery, "evaluate_and_run_recovery", lambda cfg, session: calls.append(1))

    psc.run(make_cfg(config_path=str(config_path), cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), last_split=0), dry_run=False)

    assert calls == []


def test_run_does_not_call_recovery_when_a_slice_is_submitted(monkeypatch, tmp_path):
    config_path = make_config_file(tmp_path)
    recording = RecordingSession()
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: recording)
    patch_snapshot(monkeypatch, plan=[True])
    calls = []
    monkeypatch.setattr(psc.recovery, "evaluate_and_run_recovery", lambda cfg, session: calls.append(1))

    cfg = make_cfg(config_path=str(config_path), cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), last_split=0)
    psc.run(cfg, dry_run=False)

    assert calls == []


# --- cleanup trigger, when plan comes back empty ---

SESSION = types.SimpleNamespace(campaign_stage_id=42)

def run_with_cleanup_gate(monkeypatch, tmp_path, ready, dry_run):
    """Runs with an empty plan; returns (cfg, the run_cleanup calls)."""
    config_path = make_config_file(tmp_path)
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: SESSION)
    patch_snapshot(monkeypatch, plan=[], cleanup=ready)
    monkeypatch.setattr(psc.stragglers, "manage", lambda *a, **k: None)
    monkeypatch.setattr(psc, "infer_output_definitions", lambda *a, **k: None)
    calls = []
    monkeypatch.setattr(
        psc.cleanup, "run_cleanup",
        lambda cfg, session, dry_run=False: calls.append((cfg, session, dry_run)),
    )

    cfg = make_cfg(
        config_path=str(config_path), cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"),
        last_split=5, max_splits=5, do_cleanup=True,
    )
    psc.run(cfg, dry_run=dry_run)
    return cfg, calls


def test_run_calls_cleanup_when_ready(monkeypatch, tmp_path):
    cfg, calls = run_with_cleanup_gate(monkeypatch, tmp_path, ready=True, dry_run=False)

    assert calls == [(cfg, SESSION, False)]


def test_run_does_not_call_cleanup_when_not_ready(monkeypatch, tmp_path):
    for dry_run in (False, True):
        _, calls = run_with_cleanup_gate(monkeypatch, tmp_path, ready=False, dry_run=dry_run)

        assert calls == []


def test_run_dry_run_passes_dry_run_to_cleanup_when_ready(monkeypatch, tmp_path):
    cfg, calls = run_with_cleanup_gate(monkeypatch, tmp_path, ready=True, dry_run=True)

    assert calls == [(cfg, SESSION, True)]


def test_run_manages_stragglers_only_when_no_splits_left(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: types.SimpleNamespace(
        get_progress=lambda: [], campaign_stage_id=42))
    patch_snapshot(monkeypatch, plan=[], cleanup=False)
    monkeypatch.setattr(psc.stragglers, "manage", lambda *a, **k: calls.append(k.get("dry_run")))

    psc.run(make_cfg(max_splits=5, last_split=4), dry_run=False)
    assert calls == []
    psc.run(make_cfg(max_splits=5, last_split=5), dry_run=True)
    assert calls == [True]


def test_run_survives_straggler_cache_write_failure(monkeypatch):
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: types.SimpleNamespace(
        get_progress=lambda: [], campaign_stage_id=42))
    patch_snapshot(monkeypatch, plan=[])
    ready = []
    monkeypatch.setattr(psc.stage_wrap_up, "advance", lambda *a, **k: ready.append(1))

    def boom(*a, **k):
        raise FileNotFoundError("no cache_dir")
    monkeypatch.setattr(psc.stragglers, "manage", boom)

    psc.run(make_cfg(max_splits=5, last_split=5), dry_run=False)
    assert ready == [1]


def test_run_test_launch_only_submits(monkeypatch):
    class OnlySubmits:
        def __init__(self):
            self.calls = []

        def submit_next_slice(self):
            self.calls.append("submit_next_slice")
            return "1"

    session = OnlySubmits()
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: session)

    psc.run_test_launch(make_cfg(test_launch=True, last_split=5, max_splits=5), dry_run=False)

    assert session.calls == ["submit_next_slice"]


def test_run_test_launch_dry_run_submits_nothing(monkeypatch):
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: (_ for _ in ()).throw(AssertionError("session")))

    psc.run_test_launch(make_cfg(test_launch=True), dry_run=True)


def test_run_sets_input_dataset_from_last_split_via_template(monkeypatch, tmp_path):
    # last_split counts slices already submitted, so it is the next 0-indexed
    # slice number; see docs/adr/0100.
    config_path = make_config_file(tmp_path)
    recording = RecordingSession()
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: recording)
    patch_snapshot(monkeypatch, plan=[True, False])

    cfg = make_cfg(
        config_path=str(config_path), cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"),
        last_split=4, input_dataset_template="base_slice{n}_files10000",
    )
    psc.run(cfg, dry_run=False)

    assert recording.calls == [
        ("set_input_dataset", "base_slice4_files10000"),
        ("set_subgroup", True),
        ("submit_next_slice",),
        ("set_input_dataset", "base_slice5_files10000"),
        ("set_subgroup", False),
        ("submit_next_slice",),
    ]
    assert cfg["last_split"] == 6


def test_run_dry_run_logs_dataset_names_without_calling_poms(monkeypatch, tmp_path, caplog):
    config_path = make_config_file(tmp_path)
    recording = RecordingSession()
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: recording)
    patch_snapshot(monkeypatch, plan=[True, False])

    cfg = make_cfg(
        config_path=str(config_path), cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"),
        last_split=4, input_dataset_template="base_slice{n}_files10000",
    )
    with caplog.at_level("INFO"):
        psc.run(cfg, dry_run=True)

    assert recording.calls == []
    assert cfg["last_split"] == 4
    assert "base_slice4_files10000" in caplog.text
    assert "base_slice5_files10000" in caplog.text


def test_submit_plan_without_template_dataset_leaves_stage_dataset_alone(tmp_path):
    # Recovery switches the stage to the Recovery Dataset itself and must not
    # have it overwritten by the slice template.
    recording = RecordingSession()
    cfg = make_cfg(cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), last_split=0)

    assert psc.submit_plan(cfg, recording, [True], set_input_dataset=False)

    assert recording.calls == [("set_subgroup", True), ("submit_next_slice",)]


def test_run_test_launch_makes_no_input_dataset_call(monkeypatch):
    recording = RecordingSession()
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: recording)

    psc.run_test_launch(make_cfg(test_launch=True), dry_run=False)

    assert recording.calls == [("submit_next_slice",)]


# --- when output definitions are inferred (docs/adr/0023) ---

DEFINITIONS = [{"name": "x_reco1_sbnd", "depth": 1}]


def run_inference_case(monkeypatch, tmp_path, dry_run=False, plan=(), submit_exhausts=False, recovery_ready=False,
                       recorded=None, fail=False, **cfg_overrides):
    """Runs run() with a fake inference; returns (cfg, events) where events
    lists "infer(dry_run)" and "recovery" in call order."""
    events = []
    session = RecordingSessionNoMoreSplits() if submit_exhausts else SESSION
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: session)
    patch_snapshot(monkeypatch, plan=plan, recovery=recovery_ready)
    monkeypatch.setattr(psc.sam_client, "get_sam_client", lambda experiment, sam=None: "sam")

    def infer(cfg, session, sam, dry_run=False):
        events.append(f"infer({dry_run})")
        if fail:
            raise psc.output_definitions.OutputDefinitionsError("boom")
        if not dry_run:
            state.write(cfg, "output_definitions", DEFINITIONS)
        return DEFINITIONS

    monkeypatch.setattr(psc.output_definitions, "get_output_definitions", infer)
    monkeypatch.setattr(psc.recovery, "evaluate_and_run_recovery", lambda cfg, session: events.append("recovery"))
    monkeypatch.setattr(psc.stragglers, "manage", lambda *a, **k: None)
    monkeypatch.setattr(psc.cleanup, "run_cleanup", lambda *a, **k: events.append("cleanup"))
    cfg = make_cfg(cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), **cfg_overrides)
    if recorded is not None:
        state.write(cfg, "output_definitions", recorded)
    psc.run(cfg, dry_run=dry_run)
    return cfg, events


def test_run_infers_once_when_no_splits_are_left(monkeypatch, tmp_path):
    cfg, events = run_inference_case(monkeypatch, tmp_path, max_splits=5, last_split=5, do_cleanup=True)

    assert events == ["infer(False)"]
    assert state.read(cfg, "output_definitions") == DEFINITIONS


@pytest.mark.parametrize("flags", [{"do_recovery": True}, {"do_cleanup": True}])
def test_run_infers_for_either_flag(monkeypatch, tmp_path, flags):
    _, events = run_inference_case(monkeypatch, tmp_path, max_splits=5, last_split=5, **flags)

    assert events == ["infer(False)"]


def test_run_does_not_infer_without_a_flag_or_while_splits_remain(monkeypatch, tmp_path):
    assert run_inference_case(monkeypatch, tmp_path, max_splits=5, last_split=5)[1] == []
    assert run_inference_case(monkeypatch, tmp_path, max_splits=5, last_split=4, do_cleanup=True)[1] == []


def test_run_does_not_infer_again_once_recorded(monkeypatch, tmp_path):
    _, events = run_inference_case(
        monkeypatch, tmp_path, max_splits=5, last_split=5, do_cleanup=True, recorded=DEFINITIONS,
    )

    assert events == []


def test_run_infers_again_over_a_flat_list(monkeypatch, tmp_path):
    _, events = run_inference_case(
        monkeypatch, tmp_path, max_splits=5, last_split=5, do_cleanup=True, recorded=["x_reco1_sbnd"],
    )

    assert events == ["infer(False)"]


def test_dry_run_infers_and_records_nothing(monkeypatch, tmp_path):
    cfg, events = run_inference_case(monkeypatch, tmp_path, dry_run=True, max_splits=5, last_split=5, do_cleanup=True)

    assert events == ["infer(True)"]
    assert state.read(cfg, "output_definitions") is None


def test_inference_failure_is_logged_and_the_rest_of_the_run_goes_on(monkeypatch, tmp_path, caplog):
    cfg, events = run_inference_case(
        monkeypatch, tmp_path, fail=True, max_splits=5, last_split=5, do_cleanup=True,
    )

    assert events == ["infer(False)"]
    assert "will retry next run" in caplog.text
    assert state.read(cfg, "output_definitions") is None


def test_run_infers_before_recovery_when_poms_runs_out_of_splits(monkeypatch, tmp_path):
    _, events = run_inference_case(
        monkeypatch, tmp_path, plan=[True], submit_exhausts=True, recovery_ready=True,
        max_splits=5, last_split=2, do_recovery=True,
    )

    assert events == ["infer(False)", "recovery"]


def test_run_infers_once_when_poms_runs_out_and_recovery_is_not_ready(monkeypatch, tmp_path):
    _, events = run_inference_case(
        monkeypatch, tmp_path, plan=[True], submit_exhausts=True, recovery_ready=False,
        max_splits=5, last_split=2, do_recovery=True,
    )

    assert events == ["infer(False)"]


def test_run_evaluates_recovery_when_last_split_reaches_max_splits(monkeypatch, tmp_path):
    _, events = run_inference_case(
        monkeypatch, tmp_path, recovery_ready=True, max_splits=5, last_split=5, do_recovery=True,
    )

    assert events == ["infer(False)", "recovery"]


def test_run_skips_recovery_at_max_splits_when_not_ready(monkeypatch, tmp_path):
    _, events = run_inference_case(
        monkeypatch, tmp_path, recovery_ready=False, max_splits=5, last_split=5, do_recovery=True,
    )

    assert "recovery" not in events


def test_run_dry_run_does_not_evaluate_recovery_at_max_splits(monkeypatch, tmp_path):
    _, events = run_inference_case(
        monkeypatch, tmp_path, dry_run=True, recovery_ready=True, max_splits=5, last_split=5, do_recovery=True,
    )

    assert "recovery" not in events


def run_plan(monkeypatch, tmp_path, session, plan, last_split, **cfg_overrides):
    config_path = make_config_file(tmp_path)
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: session)
    patch_snapshot(monkeypatch, plan=plan, recovery=False)
    cfg = make_cfg(config_path=str(config_path), cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), last_split=last_split, **cfg_overrides)
    psc.run(cfg, dry_run=False)


def test_reaching_max_splits_raises_one_alert(monkeypatch, tmp_path, caplog):
    caplog.set_level("INFO")

    run_plan(monkeypatch, tmp_path, RecordingSession(), [True, False], last_split=3)

    assert alert_events(caplog) == ["max_splits reached: 5 of 5 slices submitted"]


def test_submitting_below_max_splits_raises_no_alert(monkeypatch, tmp_path, caplog):
    caplog.set_level("INFO")

    run_plan(monkeypatch, tmp_path, RecordingSession(), [True, False], last_split=0)

    assert alert_events(caplog) == []


def test_poms_running_out_of_splits_early_raises_an_alert(monkeypatch, tmp_path, caplog):
    caplog.set_level("INFO")

    run_plan(monkeypatch, tmp_path, RecordingSessionNoMoreSplits(), [True, False], last_split=2)

    assert alert_events(caplog) == ["POMS has no more splits: 2 of 5 slices submitted"]


def test_a_failed_progress_fetch_is_a_poms_unavailable_failure(monkeypatch, tmp_path, caplog):
    config_path = make_config_file(tmp_path)
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: RecordingSession())

    def fail(cls, cfg, session, get_condor_progress=None):
        raise RuntimeError("HTTP status: 400")

    monkeypatch.setattr(psc.CampaignSnapshot, "take", classmethod(fail))
    cfg = make_cfg(config_path=str(config_path), cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"))

    psc.run(cfg, dry_run=False)

    assert failure_modes(caplog) == ["poms_unavailable"]


@pytest.mark.parametrize("error, mode", [
    (psc.output_definitions.OutputDefinitionsError("no postscript"), "output_definitions"),
    (type("Error", (Exception,), {"__module__": "samweb_client.exceptions"})("down"), "sam_error"),
    (KeyError("x"), "crash"),
])
def test_an_inference_failure_is_logged_with_its_mode(monkeypatch, tmp_path, caplog, error, mode):
    def fail(cfg, session, sam, dry_run=False):
        raise error

    monkeypatch.setattr(psc.output_definitions, "get_output_definitions", fail)
    monkeypatch.setattr(psc.sam_client, "get_sam_client", lambda experiment: object())
    monkeypatch.setattr(psc.output_definitions, "recorded_output_definitions", lambda cfg: None)

    psc.infer_output_definitions(make_cfg(do_recovery=True), object(), dry_run=False)

    assert failure_modes(caplog) == [mode]


def test_a_failed_straggler_check_is_a_straggler_failure(monkeypatch, caplog):
    def fail(cfg, snapshot, **kwargs):
        raise OSError("disk")

    monkeypatch.setattr(psc.stragglers, "manage", fail)

    psc._manage_stragglers(make_cfg(), object(), dry_run=False)

    assert failure_modes(caplog) == ["straggler_failed"]


# --- LaunchFailed (POMS accepted the launch, then failed it) ---

from poms_session import LaunchFailed


class ScriptedSession(RecordingSession):
    """submit_next_slice() answers from `results`; an exception in it is raised."""

    def __init__(self, results):
        super().__init__()
        self.results = iter(results)

    def submit_next_slice(self):
        self.calls.append(("submit_next_slice",))
        result = next(self.results)
        if isinstance(result, Exception):
            raise result
        return result


def plan_cfg(tmp_path, last_split=0):
    return make_cfg(cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), last_split=last_split)


def test_submit_plan_reports_whether_it_submitted_ran_out_of_splits_or_hit_a_failed_launch(tmp_path):
    assert psc.submit_plan(plan_cfg(tmp_path), ScriptedSession(["1"]), [True], set_input_dataset=False) == psc.SUBMITTED
    assert psc.submit_plan(plan_cfg(tmp_path), ScriptedSession([None]), [True], set_input_dataset=False) == psc.EXHAUSTED
    assert psc.submit_plan(plan_cfg(tmp_path), ScriptedSession([LaunchFailed("77")]), [True], set_input_dataset=False) == psc.LAUNCH_FAILED


def test_a_failed_launch_is_not_counted_stops_the_plan_and_logs_a_launch_failure(tmp_path, caplog):
    cfg = plan_cfg(tmp_path)
    session = ScriptedSession(["1", LaunchFailed("submission 77 is LaunchFailed"), "3"])

    assert psc.submit_plan(cfg, session, [True, False, False], set_input_dataset=False) == psc.LAUNCH_FAILED

    assert cfg["last_split"] == 1
    assert state.read(cfg, "last_split") == 1
    assert len([c for c in session.calls if c[0] == "submit_next_slice"]) == 2
    assert failure_modes(caplog) == ["launch_failed"]


def test_run_does_not_start_recovery_or_report_max_splits_after_a_failed_launch(monkeypatch, tmp_path, caplog):
    caplog.set_level("INFO")
    called = []
    monkeypatch.setattr(psc.recovery, "evaluate_and_run_recovery", lambda cfg, session: called.append(1))

    run_plan(monkeypatch, tmp_path, ScriptedSession([LaunchFailed("77")]), [True], last_split=4)

    assert called == []
    assert alert_events(caplog) == []
    assert failure_modes(caplog) == ["launch_failed"]


def test_run_test_launch_logs_a_failed_launch_instead_of_crashing(monkeypatch, caplog):
    class Failing:
        def __init__(self, pc, cfg):
            pass

        def submit_next_slice(self):
            raise LaunchFailed("submission 77 is LaunchFailed")

    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", Failing)

    psc.run_test_launch(make_cfg(test_launch=True), dry_run=False)

    assert any(r.levelname == "ERROR" and "LaunchFailed" in r.getMessage() for r in caplog.records)
    assert failure_modes(caplog) == ["launch_failed"]


def test_poms_running_out_of_splits_is_mailed_only_the_first_time(monkeypatch, tmp_path, caplog):
    caplog.set_level("INFO")

    for _ in range(3):
        run_plan(monkeypatch, tmp_path, RecordingSessionNoMoreSplits(), [True], last_split=2)

    assert alert_events(caplog) == ["POMS has no more splits: 2 of 5 slices submitted"]


def test_poms_running_out_of_splits_is_not_mailed_once_recovery_is_handled(monkeypatch, tmp_path, caplog):
    # After a recovery the stage is on the Recovery Dataset, with fewer splits than max_splits
    # (last_split was reset to 0), so every hourly run asks POMS for a split it will not give.
    caplog.set_level("INFO")
    state.write({"state_file": str(tmp_path / "state.json")}, "recovery_handled", True)

    run_plan(monkeypatch, tmp_path, RecordingSessionNoMoreSplits(), [True], last_split=1, do_recovery=True)

    assert alert_events(caplog) == []


# --- inferring early and prefetching the cleanup metadata ---

def run_with_early_gate(monkeypatch, tmp_path, output_expected, last_split=1, dry_run=False):
    """Runs with an empty plan; returns (the infer calls, the prefetch calls)."""
    config_path = make_config_file(tmp_path)
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: SESSION)
    patch_snapshot(monkeypatch, plan=[], output_expected=output_expected)
    monkeypatch.setattr(psc.stragglers, "manage", lambda *a, **k: None)
    infers, prefetches = [], []
    monkeypatch.setattr(psc, "infer_output_definitions", lambda cfg, session, dry_run, early=False: infers.append(early))
    monkeypatch.setattr(psc.cleanup, "prefetch", lambda cfg, sam=None, dry_run=False: prefetches.append(dry_run))
    cfg = make_cfg(config_path=str(config_path), cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"),
                   max_splits=5, last_split=last_split)
    psc.run(cfg, dry_run=dry_run)
    return infers, prefetches


def test_run_infers_early_once_a_real_submission_is_past_half_way(monkeypatch, tmp_path):
    infers, _ = run_with_early_gate(monkeypatch, tmp_path, output_expected=True)

    assert infers == [True]


def test_run_does_not_infer_early_before_that(monkeypatch, tmp_path):
    infers, _ = run_with_early_gate(monkeypatch, tmp_path, output_expected=False)

    assert infers == []


def test_run_infers_the_usual_way_when_no_splits_are_left(monkeypatch, tmp_path):
    infers, _ = run_with_early_gate(monkeypatch, tmp_path, output_expected=True, last_split=5)

    assert infers == [False]


@pytest.mark.parametrize("dry_run", [False, True])
def test_run_prefetches_the_cleanup_metadata_every_run(monkeypatch, tmp_path, dry_run):
    _, prefetches = run_with_early_gate(monkeypatch, tmp_path, output_expected=False, dry_run=dry_run)

    assert prefetches == [dry_run]


def test_an_early_inference_that_fails_is_silent(monkeypatch, tmp_path, caplog):
    def fail(cfg, session, sam, dry_run=False):
        logging.info("step: looking for outputs")
        raise psc.output_definitions.OutputDefinitionsError("no output definition found")

    monkeypatch.setattr(psc.output_definitions, "get_output_definitions", fail)
    monkeypatch.setattr(psc.sam_client, "get_sam_client", lambda experiment: object())
    monkeypatch.setattr(psc.output_definitions, "recorded_output_definitions", lambda cfg: None)
    caplog.set_level(logging.INFO)

    psc.infer_output_definitions(make_cfg(do_cleanup=True), object(), dry_run=False, early=True)

    assert caplog.records == []
    assert logging.root.manager.disable == 0


def test_an_early_inference_that_succeeds_logs_one_line(monkeypatch, tmp_path, caplog):
    recorded = []

    def infer(cfg, session, sam, dry_run=False):
        logging.info("step: looking for outputs")
        recorded.append({"name": "x_reco1_sbnd", "depth": 1})

    monkeypatch.setattr(psc.output_definitions, "get_output_definitions", infer)
    monkeypatch.setattr(psc.sam_client, "get_sam_client", lambda experiment: object())
    monkeypatch.setattr(psc.output_definitions, "recorded_output_definitions", lambda cfg: list(recorded))
    caplog.set_level(logging.INFO)

    psc.infer_output_definitions(make_cfg(do_cleanup=True), object(), dry_run=False, early=True)

    assert [r.getMessage() for r in caplog.records] == ["output definitions: recorded early, 1 definition(s)"]


def test_an_early_inference_does_nothing_on_a_dry_run(monkeypatch):
    monkeypatch.setattr(psc.output_definitions, "recorded_output_definitions", lambda cfg: None)
    monkeypatch.setattr(psc.output_definitions, "get_output_definitions", lambda *a, **k: pytest.fail("inferred"))

    psc.infer_output_definitions(make_cfg(do_cleanup=True), object(), dry_run=True, early=True)


# --- entry points start from any directory ---

@pytest.mark.parametrize("script", [
    "scripts/poms_auto_submit.py", "scripts/show_output_definitions.py", "scripts/cleanup/duplicate_cleanup.py",
])
def test_an_entry_point_starts_from_another_directory(tmp_path, script):
    import os
    import subprocess

    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

    result = subprocess.run(
        [sys.executable, os.path.join(repo, script), "--help"], cwd=tmp_path, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=60,
    )

    assert result.returncode == 0, result.stdout


def test_migration_alone_is_enough_to_infer_the_output_definitions(monkeypatch):
    called = []
    monkeypatch.setattr(psc.output_definitions, "recorded_output_definitions", lambda cfg: None)
    monkeypatch.setattr(psc.sam_client, "get_sam_client", lambda experiment: object())
    monkeypatch.setattr(psc.output_definitions, "get_output_definitions", lambda *a, **k: called.append(1))

    psc.infer_output_definitions(make_cfg(do_migration=True), object(), dry_run=False)

    assert called == [1]

# --- log lines and the pointers at the end of a run ---

def test_the_log_pointers_name_the_logs_directory_once_then_each_active_step(caplog):
    caplog.set_level(logging.INFO)
    cfg = make_cfg(cache_dir="/x/logs/camp", log_pointers=[psc.CLEANUP_POINTER, "The migration logs can be found in $LOGS/migration/"])

    psc.log_pointers(cfg)

    assert [r.getMessage() for r in caplog.records] == [
        "LOGS=/x/logs/camp/",
        "The retired file paths and cleanup logs are listed in $LOGS/cleanup/",
        "The migration logs can be found in $LOGS/migration/",
    ]


def test_there_are_no_pointers_when_no_step_ran(caplog):
    caplog.set_level(logging.INFO)

    psc.log_pointers(make_cfg(cache_dir="/x/logs/camp"))

    assert caplog.records == []


def test_a_run_that_does_cleanup_points_at_the_cleanup_logs(monkeypatch, tmp_path):
    cfg, _ = run_with_cleanup_gate(monkeypatch, tmp_path, ready=True, dry_run=False)

    assert cfg["log_pointers"] == [psc.CLEANUP_POINTER]


def test_a_run_that_does_no_cleanup_has_no_pointers(monkeypatch, tmp_path):
    cfg, _ = run_with_cleanup_gate(monkeypatch, tmp_path, ready=False, dry_run=False)

    assert "log_pointers" not in cfg


def test_the_log_directory_is_absolute_even_for_a_relative_config_path(monkeypatch, tmp_path):
    (tmp_path / "configs").mkdir()
    ini = tmp_path / "configs" / "c.ini"
    ini.write_text("[poms]\nexperiment = sbnd\ncampaign_name = camp\ncampaign_stage_name = s\n[decision]\npct_complete_threshold = 70\nmax_splits = 5\ninput_dataset_template = camp_slice{n}\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(psc, "setup_poms_client_path", lambda: None)

    cfg = psc.load_config("configs/c.ini")

    assert cfg["cache_dir"] == str(tmp_path / "logs" / "camp")


def test_a_run_that_does_migration_points_at_the_migration_logs(monkeypatch, tmp_path):
    config_path = make_config_file(tmp_path)
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: SESSION)
    patch_snapshot(monkeypatch, plan=[])
    monkeypatch.setattr(psc.CampaignSnapshot, "take", classmethod(
        lambda cls, cfg, session, get_condor_progress=None: FakeSnapshot([], True, False)))
    monkeypatch.setattr(psc.stragglers, "manage", lambda *a, **k: None)
    monkeypatch.setattr(psc, "infer_output_definitions", lambda *a, **k: None)
    calls = []
    monkeypatch.setattr(psc.stage_wrap_up.migration, "advance", lambda cfg, dry_run=False: calls.append(dry_run))
    cfg = make_cfg(config_path=str(config_path), cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"),
                   max_splits=5, last_split=5, do_migration=True)

    psc.run(cfg, dry_run=False)

    assert calls == [False]
    assert cfg["log_pointers"] == [psc.MIGRATION_POINTER]


@pytest.mark.parametrize("do_recovery, handled, may_remove", [
    (True, False, True), (True, True, False), (False, False, False),
])
def test_stalled_submissions_are_removed_only_when_a_recovery_follows(monkeypatch, tmp_path, do_recovery, handled, may_remove):
    calls = []
    monkeypatch.setattr(psc.stragglers, "manage", lambda *a, **k: calls.append(k["may_remove"]))
    monkeypatch.setattr(psc.recovery, "is_handled", lambda cfg: handled)

    psc._manage_stragglers(make_cfg(do_recovery=do_recovery), object(), dry_run=False)

    assert calls == [may_remove]


def test_the_stalled_jobs_mail_reads_completion_against_the_full_input_not_the_slice(monkeypatch):
    seen = []
    monkeypatch.setattr(psc.stragglers, "manage", lambda *a, **k: seen.append(k["output_completion"]()))
    monkeypatch.setattr(psc.sam_client, "get_sam_client", lambda experiment, sam=None: "sam")
    monkeypatch.setattr(
        psc.output_definitions, "output_completion",
        lambda cfg, dataset, sam: (dataset, sam),
    )
    session = types.SimpleNamespace(get_stage_params=lambda: {"dataset": "in_ds_camp_recovery_campaign"})

    psc._manage_stragglers(make_cfg(), object(), dry_run=False, session=session)

    # The stage's dataset is one slice; the template gives the full input (docs/adr/0100).
    assert seen == [("test_dataset", "sam")]


# --- after recovery the stage keeps the Recovery Dataset (docs/adr/0100) ---

def run_after_recovery(monkeypatch, tmp_path, handled):
    session = RecordingSession()
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: session)
    patch_snapshot(monkeypatch, plan=[True])
    cfg = make_cfg(cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), last_split=1, max_splits=5,
                   do_recovery=True, input_dataset_template="mc_x_slice{n}_files10000")
    state.write(cfg, "recovery_handled", handled)
    psc.run(cfg, dry_run=False)
    return [c for c in session.calls if c[0] == "set_input_dataset"]


def test_once_recovery_is_handled_the_slice_template_is_not_applied(monkeypatch, tmp_path):
    assert run_after_recovery(monkeypatch, tmp_path, handled=True) == []


def test_before_recovery_the_slice_template_is_applied(monkeypatch, tmp_path):
    assert run_after_recovery(monkeypatch, tmp_path, handled=False) == [("set_input_dataset", "mc_x_slice1_files10000")]


def test_a_dry_run_after_recovery_names_the_recovery_dataset_not_a_slice(monkeypatch, tmp_path, caplog):
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: RecordingSession())
    patch_snapshot(monkeypatch, plan=[True])
    cfg = make_cfg(cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), last_split=0, max_splits=1,
                   do_recovery=True, input_dataset_template="mc_x_slice{n}_files10000")
    state.write(cfg, "recovery_handled", True)
    caplog.set_level("INFO")

    psc.run(cfg, dry_run=True)

    assert "Recovery Dataset" in caplog.text
    assert "mc_x_slice0" not in caplog.text


# --- a per-slice stage must have no split type (docs/adr/0100) ---

class StageSession(RecordingSession):
    def __init__(self, split_type):
        super().__init__()
        self.split_type = split_type

    def get_stage_params(self):
        if isinstance(self.split_type, Exception):
            raise self.split_type
        return {"dataset": "mc_x_slice0_files10000", "cs_split_type": self.split_type}


def run_with_split_type(monkeypatch, tmp_path, split_type, dry_run=False):
    session = StageSession(split_type)
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())
    monkeypatch.setattr(psc, "PomsSession", lambda pc, cfg: session)
    patch_snapshot(monkeypatch, plan=[True])
    cfg = make_cfg(cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json"), last_split=0, max_splits=5)
    psc.run(cfg, dry_run=dry_run)
    return session.calls


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_stage_with_a_split_type_gets_nothing_submitted_and_a_failure_logged(monkeypatch, tmp_path, caplog, dry_run):
    calls = run_with_split_type(monkeypatch, tmp_path, "nfiles(1)", dry_run=dry_run)

    assert calls == []
    assert failure_modes(caplog) == ["split_type_set"]
    assert "nfiles(1)" in caplog.text


def test_a_stage_without_a_split_type_is_submitted(monkeypatch, tmp_path, caplog):
    calls = run_with_split_type(monkeypatch, tmp_path, None)

    assert ("submit_next_slice",) in calls
    assert failure_modes(caplog) == []


def test_a_failed_stage_read_skips_the_run(monkeypatch, tmp_path, caplog):
    calls = run_with_split_type(monkeypatch, tmp_path, RuntimeError("HTTP status: 502"))

    assert calls == []
    assert failure_modes(caplog) == ["poms_unavailable"]
