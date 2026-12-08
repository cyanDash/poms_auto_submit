import json
import types
from datetime import datetime

import pytest

import poms_session
from helpers import make_cfg
import logging
from poms_session import PomsSession

# poms_session.raw_poms_call is imported by name into this module (`from
# poms_raw_client import raw_poms_call`), so submit_next_slice() tests
# monkeypatch it there -- raw_poms_call's own auth/POST plumbing is
# test_poms_raw_client.py's concern, not this file's.


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    # submit_next_slice() polls, sleeping JOBSUB_ID_POLL_SECONDS between
    # attempts, until POMS assigns a jobsub_job_id -- don't actually block
    # the test suite on that.
    monkeypatch.setattr(poms_session.time, "sleep", lambda seconds: None)


# Real response shape for a launch_jobs call (confirmed live, 2026-08-14):
# a redirect URL with submission_id in the query string, not "..._<digits>".
REAL_LAUNCH_JOBS_URL = (
    "https://pomsgpvm02.fnal.gov:9443/poms/list_launch_file/sbnd/analysis"
    "?campaign_stage_id=26938&submission_id=555"
)

# Real launch_jobs failure body once a campaign stage's Input Dataset is
# exhausted (confirmed live, campaign_stage_id=26971, decode_reco1_reco2_caf,
# 2026-09-02) -- see docs/poms_client_gotchas.md.
REAL_NO_MORE_SPLITS_BODY_THIS_CAMPAIGN = "Unknown error AssertionError('No more splits in this campaign.')"

# Newer wording (confirmed live, campaign_stage_id=27127, 2026-10-08): names the
# campaign and stage instead of "this campaign", and no AssertionError wrapper.
REAL_NO_MORE_SPLITS_BODY_NAMED = (
    "No more splits in campaign 'sdas1_ torch_vs_triton_output_comparison' "
    "stage 'gen_g4_detsim_torch_triton_comparison' (campaign_stage_id=27127)."
)


def make_session(cfg=None, **pc_overrides):
    pc_overrides.setdefault("update_session_experiment", lambda experiment: None)
    pc_overrides.setdefault("update_session_role", lambda role: None)
    pc_overrides.setdefault("get_campaign_stage_id", lambda experiment, campaign_name, stage_name: 42)
    pc_overrides.setdefault(
        "submission_details",
        lambda experiment, role, submission_id: (True, {"submission": {"jobsub_job_id": "default-job-id"}}),
    )
    fake_pc = types.SimpleNamespace(**pc_overrides)
    return PomsSession(fake_pc, cfg or make_cfg())


def test_construction_sets_session_identity():
    calls = []
    session = make_session(
        update_session_experiment=lambda experiment: calls.append(("experiment", experiment)),
        update_session_role=lambda role: calls.append(("role", role)),
    )
    assert calls == [("experiment", "sbnd"), ("role", "production")]


def test_campaign_stage_id_is_resolved_once_and_cached():
    calls = []
    session = make_session(
        get_campaign_stage_id=lambda experiment, campaign_name, stage_name: calls.append(1) or 42,
    )
    assert session.campaign_stage_id == 42
    assert session.campaign_stage_id == 42
    assert len(calls) == 1


def test_get_progress_with_no_submissions_returns_empty_list():
    session = make_session(
        campaign_stage_submissions=lambda experiment, role, campaign_name, stage_name: (
            True,
            {"data": {"submissions": []}},
        ),
    )

    assert session.get_progress() == []


def test_get_progress_returns_all_running_submissions():
    submissions = [
        {"submission_id": 100, "status": "Running"},
        {"submission_id": 102, "status": "Located", "created": "2000-01-01T00:00:00"},
        {"submission_id": 101, "status": "Running"},
    ]
    details_by_id = {
        100: {"submission_id": "100", "submission": {"jobsub_job_id": "100@jobsub01.fnal.gov"}},
        101: {"submission_id": "101", "submission": {"jobsub_job_id": "101@jobsub01.fnal.gov"}},
    }
    session = make_session(
        campaign_stage_submissions=lambda experiment, role, campaign_name, stage_name: (
            True,
            {"data": {"submissions": submissions}},
        ),
        submission_details=lambda experiment, role, submission_id: (True, details_by_id[submission_id]),
    )

    assert session.get_progress() == [
        {
            "submission_id": 100, "status": "Running",
            "jobsub_job_id": "100@jobsub01.fnal.gov", "subgroup": None,
        },
        {
            "submission_id": 101, "status": "Running",
            "jobsub_job_id": "101@jobsub01.fnal.gov", "subgroup": None,
        },
    ]


def test_get_progress_treats_held_as_active_alongside_running():
    # A Submission flips Running -> Held as soon as any job is held, even if
    # most of it is still progressing fine -- still in-flight, not dropped.
    submissions = [
        {"submission_id": 100, "status": "Held"},
        {"submission_id": 101, "status": "Running"},
        {"submission_id": 102, "status": "Located", "created": "2000-01-01T00:00:00"},
    ]
    details_by_id = {
        100: {"submission_id": "100", "submission": {"jobsub_job_id": None}},
        101: {"submission_id": "101", "submission": {"jobsub_job_id": None}},
    }
    session = make_session(
        campaign_stage_submissions=lambda experiment, role, campaign_name, stage_name: (
            True,
            {"data": {"submissions": submissions}},
        ),
        submission_details=lambda experiment, role, submission_id: (True, details_by_id[submission_id]),
    )

    assert session.get_progress() == [
        {
            "submission_id": 100, "status": "Held", "jobsub_job_id": None, "subgroup": None,
        },
        {
            "submission_id": 101, "status": "Running", "jobsub_job_id": None, "subgroup": None,
        },
    ]


def test_get_progress_treats_new_as_active_alongside_running_and_held():
    # New hasn't started progressing yet, but it's still in-flight (a slice
    # already queued), not idle/abandoned -- shouldn't be skipped over.
    submissions = [
        {"submission_id": 100, "status": "New"},
        {"submission_id": 101, "status": "Located", "created": "2000-01-01T00:00:00"},
    ]
    details_by_id = {
        100: {"submission_id": "100", "submission": {"jobsub_job_id": None}},
    }
    session = make_session(
        campaign_stage_submissions=lambda experiment, role, campaign_name, stage_name: (
            True,
            {"data": {"submissions": submissions}},
        ),
        submission_details=lambda experiment, role, submission_id: (True, details_by_id[submission_id]),
    )

    assert session.get_progress() == [
        {
            "submission_id": 100, "status": "New", "jobsub_job_id": None, "subgroup": None,
        },
    ]


def test_get_progress_treats_idle_as_active_alongside_running_and_held():
    # Idle hasn't started progressing yet either, but it's queued and
    # in-flight -- same reasoning as New, shouldn't be skipped over.
    submissions = [
        {"submission_id": 100, "status": "Idle"},
        {"submission_id": 101, "status": "Located", "created": "2000-01-01T00:00:00"},
    ]
    details_by_id = {
        100: {"submission_id": "100", "submission": {"jobsub_job_id": None}},
    }
    session = make_session(
        campaign_stage_submissions=lambda experiment, role, campaign_name, stage_name: (
            True,
            {"data": {"submissions": submissions}},
        ),
        submission_details=lambda experiment, role, submission_id: (True, details_by_id[submission_id]),
    )

    assert session.get_progress() == [
        {
            "submission_id": 100, "status": "Idle", "jobsub_job_id": None, "subgroup": None,
        },
    ]


def test_get_progress_parses_subgroup_from_command_executed():
    # subgroup isn't a flat field -- it only shows up inside the literal
    # jobsub command POMS actually ran (confirmed live 2026-08-26, see
    # docs/poms_client_gotchas.md). The stage's *current* param_overrides
    # get overwritten by later runs and can't be trusted for this.
    submissions = [{"submission_id": 100, "status": "Running"}]
    details = {
        "submission_id": "100",
        "submission": {
            "jobsub_job_id": "100@jobsub01.fnal.gov",
            "command_executed": "jobsub_submit ... --group=sbnd --subgroup=pro --role=production ...",
        },
    }
    session = make_session(
        campaign_stage_submissions=lambda experiment, role, campaign_name, stage_name: (
            True,
            {"data": {"submissions": submissions}},
        ),
        submission_details=lambda experiment, role, submission_id: (True, details),
    )

    assert session.get_progress()[0]["subgroup"] == "pro"


def test_get_progress_subgroup_is_none_when_command_executed_is_missing():
    submissions = [{"submission_id": 100, "status": "Running"}]
    details = {"submission_id": "100", "submission": {"jobsub_job_id": None}}
    session = make_session(
        campaign_stage_submissions=lambda experiment, role, campaign_name, stage_name: (
            True,
            {"data": {"submissions": submissions}},
        ),
        submission_details=lambda experiment, role, submission_id: (True, details),
    )

    assert session.get_progress()[0]["subgroup"] is None


# --- static-field cache -- see docs/adr/0008-cache-static-submission-fields.md ---

def test_get_progress_uses_cache_and_skips_submission_details(tmp_path):
    submissions = [{"submission_id": 100, "status": "Running"}]
    (tmp_path / "state.json").write_text(
        json.dumps({"submissions": {"100": {"jobsub_job_id": "cached@jobsub01.fnal.gov", "subgroup": "pro"}}})
    )
    calls = []
    session = make_session(
        cfg=make_cfg(cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json")),
        campaign_stage_submissions=lambda experiment, role, campaign_name, stage_name: (
            True, {"data": {"submissions": submissions}},
        ),
        submission_details=lambda experiment, role, submission_id: calls.append(submission_id) or (True, {}),
    )

    entry = session.get_progress()[0]

    assert calls == []
    assert entry["jobsub_job_id"] == "cached@jobsub01.fnal.gov"
    assert entry["subgroup"] == "pro"


def test_get_progress_cache_miss_fetches_and_writes_cache(tmp_path):
    submissions = [{"submission_id": 100, "status": "Running"}]
    details = {
        "submission_id": "100",
        "submission": {
            "jobsub_job_id": "100@jobsub01.fnal.gov",
            "command_executed": "jobsub_submit ... --subgroup=pro ...",
        },
    }
    session = make_session(
        cfg=make_cfg(cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json")),
        campaign_stage_submissions=lambda experiment, role, campaign_name, stage_name: (
            True, {"data": {"submissions": submissions}},
        ),
        submission_details=lambda experiment, role, submission_id: (True, details),
    )

    entry = session.get_progress()[0]

    assert entry["jobsub_job_id"] == "100@jobsub01.fnal.gov"
    assert entry["subgroup"] == "pro"

    written = json.loads((tmp_path / "state.json").read_text())["submissions"]
    assert written == {"100": {"jobsub_job_id": "100@jobsub01.fnal.gov", "subgroup": "pro"}}


def test_get_progress_only_fetches_uncached_submissions(tmp_path):
    submissions = [
        {"submission_id": 100, "status": "Running"},
        {"submission_id": 101, "status": "Running"},
    ]
    (tmp_path / "state.json").write_text(
        json.dumps({"submissions": {"100": {"jobsub_job_id": "cached@jobsub01.fnal.gov", "subgroup": None}}})
    )
    calls = []
    details = {"submission_id": "101", "submission": {"jobsub_job_id": "101@jobsub01.fnal.gov"}}
    session = make_session(
        cfg=make_cfg(cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json")),
        campaign_stage_submissions=lambda experiment, role, campaign_name, stage_name: (
            True, {"data": {"submissions": submissions}},
        ),
        submission_details=lambda experiment, role, submission_id: calls.append(submission_id) or (True, details),
    )

    result = session.get_progress()

    assert calls == [101]
    assert result[0]["jobsub_job_id"] == "cached@jobsub01.fnal.gov"
    assert result[1]["jobsub_job_id"] == "101@jobsub01.fnal.gov"

    written = json.loads((tmp_path / "state.json").read_text())["submissions"]
    assert written == {
        "100": {"jobsub_job_id": "cached@jobsub01.fnal.gov", "subgroup": None},
        "101": {"jobsub_job_id": "101@jobsub01.fnal.gov", "subgroup": None},
    }


def test_get_jobsub_job_id_writes_cache_on_success(tmp_path):
    session = make_session(
        cfg=make_cfg(cache_dir=str(tmp_path), state_file=str(tmp_path / "state.json")),
        submission_details=lambda experiment, role, submission_id: (
            True,
            {"submission": {"jobsub_job_id": "71717566@jobsub03.fnal.gov", "command_executed": "... --subgroup=standard ..."}},
        ),
    )

    session._get_jobsub_job_id("555")

    written = json.loads((tmp_path / "state.json").read_text())["submissions"]
    assert written == {"555": {"jobsub_job_id": "71717566@jobsub03.fnal.gov", "subgroup": "standard"}}


def test_cache_is_noop_without_cache_dir():
    # make_cfg() sets no cache_dir -- every existing test relies on this:
    # submission_details() is always called fresh, nothing is written to disk.
    calls = []
    submissions = [{"submission_id": 100, "status": "Running"}]
    session = make_session(
        campaign_stage_submissions=lambda experiment, role, campaign_name, stage_name: (
            True, {"data": {"submissions": submissions}},
        ),
        submission_details=lambda experiment, role, submission_id: calls.append(submission_id)
        or (True, {"submission": {"jobsub_job_id": "x"}}),
    )

    session.get_progress()
    session.get_progress()

    assert calls == [100, 100]
    assert session.cache_file is None


def test_get_stage_params_finds_named_stage():
    stages = [
        {"name": "other_stage", "dataset": "other_dataset"},
        {"name": "test_stage", "dataset": "target_dataset"},
    ]
    session = make_session(show_campaign_stages=lambda campaign_name: (True, {"campaign_stages": stages}))

    assert session.get_stage_params() == {"name": "test_stage", "dataset": "target_dataset"}


def test_get_stage_params_raises_when_stage_not_found():
    session = make_session(
        show_campaign_stages=lambda campaign_name: (True, {"campaign_stages": [{"name": "other_stage"}]}),
    )

    with pytest.raises(RuntimeError):
        session.get_stage_params()


def test_update_stage_params_is_noop_when_no_updates():
    calls = []
    session = make_session(update_stage_param_overrides=lambda *a, **kw: calls.append((a, kw)))

    session.update_stage_params(updates={})

    assert calls == []


def test_update_stage_params_applies_param_overrides():
    # Real poms_client.update_stage_param_overrides() returns a single
    # stringified-tuple value on success, not an (ok, data) pair.
    calls = []

    def fake_update(experiment, campaign_stage, param_overrides=None):
        calls.append((experiment, campaign_stage, param_overrides))
        return "([('numjobs', '10')], None)"

    session = make_session(update_stage_param_overrides=fake_update)

    session.update_stage_params(updates={"numjobs": "10"})

    # requests' form-encoder flattens a dict *value* down to just its keys
    # (dropping the values), so param_overrides must be sent as a
    # pre-serialized Python-literal string, not a raw dict.
    assert calls == [("sbnd", 42, "[('numjobs', '10')]")]


def test_update_stage_params_raises_on_failure():
    # The server returns None when it can't find the campaign stage.
    session = make_session(update_stage_param_overrides=lambda *a, **kw: None)

    with pytest.raises(RuntimeError):
        session.update_stage_params(updates={"numjobs": "10"})


# Real response recorded 2026-08-14 from a live, idempotent
# update_stage_param_overrides call against campaign_stage_id=26938
# (sdas1's own HNL campaign, not shared production) -- setting
# -Oglobal.neventsperjob= back to its own current value "10". Pins down the
# real success-response shape server-side (see fermitools/poms's
# StagesPOMS.py: returns str((stage.param_overrides, stage.test_param_overrides))).
REAL_UPDATE_STAGE_PARAM_OVERRIDES_RESPONSE = (
    "([['--stage=', 'gen_g4_detsim_reco1_reco2_caf'], "
    "['-Oglobal.fclname=', 'prodMeVPrtl_hnl_mupi_m_300_Um4_1p00e7_TPC_sbnd'], "
    "['-Oglobal.fclfile1=', 'prodMeVPrtl_hnl_mupi_m_300_Um4_1p00e7_TPC_sbnd.fcl'], "
    "['-Oglobal.fclfile2=', 'standard_g4_sbnd.fcl'], "
    "['-Oglobal.fclfile3=', 'standard_detsim_sbnd.fcl'], "
    "['-Oglobal.fclfile4=', 'standard_reco1_sbnd.fcl'], "
    "['-Oglobal.fclfile5=', 'standard_reco2_sbnd.fcl '], "
    "['-Oglobal.fclfile6=', 'cafmakerjob_sbnd_sce_and_fluxwgt_and_g4rw.fcl'], "
    "['-Oglobal.neventsperjob=', '10'], "
    "['-Osubmit.N=', '1000'], "
    "['-Osubmit.maxConcurrent=', '1000'], "
    "['-Osubmit.memory=', '8GB'], "
    "['-Osubmit.disk=', '2GB'], "
    "['-Osubmit.expected-lifetime=', '8h']], None)"
)


def test_update_stage_params_handles_real_recorded_response():
    session = make_session(
        get_campaign_stage_id=lambda experiment, campaign_name, stage_name: 26938,
        update_stage_param_overrides=lambda *a, **kw: REAL_UPDATE_STAGE_PARAM_OVERRIDES_RESPONSE,
    )

    # should not raise: a non-None response is treated as success
    session.update_stage_params(updates={"-Oglobal.neventsperjob=": "10"})


def test_set_subgroup_true_sets_pro_override():
    calls = []
    session = make_session(update_stage_param_overrides=lambda *a, **kw: calls.append(kw) or "(ok, None)")

    session.set_subgroup(True)

    assert calls == [{"param_overrides": "[('-Osubmit.subgroup=', 'pro')]"}]


def test_set_subgroup_false_clears_override():
    calls = []
    session = make_session(update_stage_param_overrides=lambda *a, **kw: calls.append(kw) or "(ok, None)")

    session.set_subgroup(False)

    assert calls == [{"param_overrides": "[('-Osubmit.subgroup=', '')]"}]


def fake_raw_poms_call(monkeypatch, result):
    """result: (res, status) to return, or a callable(pc, method, **kw) -> (res, status)."""
    fn = result if callable(result) else (lambda pc, method, **kw: result)
    monkeypatch.setattr(poms_session, "raw_poms_call", fn)


def test_set_recovery_input_dataset_sends_dataset_and_reset_split(monkeypatch):
    calls = []
    fake_raw_poms_call(monkeypatch, lambda pc, method, **kw: calls.append((method, kw)) or ("ok", 200))
    session = make_session()

    session.set_recovery_input_dataset("my_recovery_dataset")

    method, kwargs = calls[0]
    assert method == "update_campaign_stage"
    assert kwargs["campaign_stage"] == 42
    assert kwargs["dataset"] == "my_recovery_dataset"
    assert kwargs["cs_last_split"] == 0


def test_set_recovery_input_dataset_raises_on_failure(monkeypatch):
    fake_raw_poms_call(monkeypatch, ("some real error text", 500))
    session = make_session()

    with pytest.raises(RuntimeError, match="some real error text"):
        session.set_recovery_input_dataset("my_recovery_dataset")


def test_submit_next_slice_returns_submission_id_on_success(monkeypatch):
    fake_raw_poms_call(monkeypatch, (REAL_LAUNCH_JOBS_URL, 303))
    session = make_session()

    assert session.submit_next_slice() == "555"


def test_submit_next_slice_raises_with_real_body_on_other_failure(monkeypatch):
    fake_raw_poms_call(monkeypatch, ("some real unmangled error text", 500))
    session = make_session()

    with pytest.raises(RuntimeError, match="some real unmangled error text"):
        session.submit_next_slice()


def test_submit_next_slice_returns_none_when_no_more_splits(monkeypatch):
    # Confirmed real body once a campaign stage's Input Dataset is exhausted
    # -- treated as graceful completion, not a failure; see
    # docs/poms_client_gotchas.md.
    fake_raw_poms_call(monkeypatch, (REAL_NO_MORE_SPLITS_BODY_THIS_CAMPAIGN, 400))
    session = make_session()

    assert session.submit_next_slice() is None


def test_submit_next_slice_returns_none_on_named_no_more_splits_body(monkeypatch):
    fake_raw_poms_call(monkeypatch, (REAL_NO_MORE_SPLITS_BODY_NAMED, 400))
    session = make_session()

    assert session.submit_next_slice() is None


def test_submit_next_slice_omits_test_launch_by_default(monkeypatch):
    calls = []
    fake_raw_poms_call(monkeypatch, lambda pc, method, **kw: calls.append(kw) or (REAL_LAUNCH_JOBS_URL, 303))
    session = make_session()

    session.submit_next_slice()

    assert calls[0]["test_launch"] is None


def test_submit_next_slice_passes_test_launch_when_enabled(monkeypatch):
    calls = []
    fake_raw_poms_call(monkeypatch, lambda pc, method, **kw: calls.append(kw) or (REAL_LAUNCH_JOBS_URL, 303))
    session = make_session(cfg=make_cfg(test_launch=True))

    session.submit_next_slice()

    assert calls[0]["test_launch"] == 1


def test_submit_next_slice_waits_before_looking_up_jobsub_job_id(monkeypatch):
    calls = []
    monkeypatch.setattr(poms_session.time, "sleep", lambda seconds: calls.append(("sleep", seconds)))
    fake_raw_poms_call(monkeypatch, (REAL_LAUNCH_JOBS_URL, 303))
    session = make_session(
        submission_details=lambda experiment, role, submission_id: calls.append(("submission_details",))
        or (True, {"submission": {"jobsub_job_id": "71717566@jobsub03.fnal.gov"}}),
    )

    session.submit_next_slice()

    assert calls == [("sleep", poms_session.JOBSUB_ID_POLL_SECONDS), ("submission_details",)]


def test_submit_next_slice_looks_up_jobsub_job_id(monkeypatch):
    calls = []
    fake_raw_poms_call(monkeypatch, (REAL_LAUNCH_JOBS_URL, 303))
    session = make_session(
        submission_details=lambda experiment, role, submission_id: calls.append(submission_id)
        or (True, {"submission": {"jobsub_job_id": "71717566@jobsub03.fnal.gov"}}),
    )

    session.submit_next_slice()

    assert calls == ["555"]


def test_submit_next_slice_polls_until_jobsub_job_id_is_assigned(monkeypatch):
    # First two lookups come back with no job id yet (not assigned), the
    # third has it -- submit_next_slice should keep polling rather than
    # giving up after the first miss.
    responses = [
        (True, {"submission": {"jobsub_job_id": None}}),
        (True, {"submission": {"jobsub_job_id": None}}),
        (True, {"submission": {"jobsub_job_id": "71717566@jobsub03.fnal.gov"}}),
    ]
    calls = []
    fake_raw_poms_call(monkeypatch, (REAL_LAUNCH_JOBS_URL, 303))
    session = make_session(
        submission_details=lambda experiment, role, submission_id: calls.append(1) or responses[len(calls) - 1],
    )

    assert session.submit_next_slice() == "555"
    assert len(calls) == 3


def test_submit_next_slice_keeps_polling_through_lookup_failures(monkeypatch):
    # A failed submission_details() call (ok=False, or an exception) doesn't
    # end the poll -- it's treated as "not assigned yet", same as a bare
    # None, and polling continues until a real job id shows up.
    responses = [(False, {}), (True, {"submission": {"jobsub_job_id": "71717566@jobsub03.fnal.gov"}})]
    calls = []
    fake_raw_poms_call(monkeypatch, (REAL_LAUNCH_JOBS_URL, 303))
    session = make_session(
        submission_details=lambda experiment, role, submission_id: calls.append(1) or responses[len(calls) - 1],
    )

    assert session.submit_next_slice() == "555"
    assert len(calls) == 2


# --- 72h window: docs/adr/0017 / issue #9 ---

WINDOW_NOW = datetime(2026, 9, 20, 12, 0, 0)


def window_session(submissions, **kwargs):
    return make_session(
        campaign_stage_submissions=lambda experiment, role, campaign_name, stage_name: (
            True, {"data": {"submissions": submissions}},
        ),
        **kwargs,
    )


def test_get_progress_window_includes_recent_terminal_submissions():
    session = window_session([
        {"submission_id": 1, "status": "Located", "created": "2026-09-19T12:00:00"},
        {"submission_id": 2, "status": "Failed", "created": "2026-09-17T12:01:00"},
    ])

    ids = [e["submission_id"] for e in session.get_progress(now=WINDOW_NOW)]

    assert ids == [1, 2]


def test_get_progress_window_excludes_old_terminal_submissions():
    session = window_session([
        {"submission_id": 1, "status": "Located", "created": "2026-09-17T11:59:00"},
        {"submission_id": 2, "status": "Completed", "created": "2026-09-19T12:00:00"},
    ])

    ids = [e["submission_id"] for e in session.get_progress(now=WINDOW_NOW)]

    assert ids == [2]


def test_get_progress_window_includes_old_poms_active_submissions():
    session = window_session([
        {"submission_id": 1, "status": "Held", "created": "2026-08-01T12:00:00"},
        {"submission_id": 2, "status": "Located", "created": "2026-08-01T12:00:00"},
    ])

    ids = [e["submission_id"] for e in session.get_progress(now=WINDOW_NOW)]

    assert ids == [1]


def test_get_progress_window_carries_poms_status_as_data():
    session = window_session([{"submission_id": 1, "status": "Located", "created": "2026-09-20T11:00:00"}])

    entry = session.get_progress(now=WINDOW_NOW)[0]

    assert entry["status"] == "Located"


def test_get_progress_window_reads_cache_for_terminal_submissions(tmp_path):
    (tmp_path / "state.json").write_text(
        json.dumps({"submissions": {"1": {"jobsub_job_id": "9@jobsub01.fnal.gov", "subgroup": "pro"}}})
    )
    calls = []
    session = window_session(
        [{"submission_id": 1, "status": "Located", "created": "2026-09-20T11:00:00"}],
        submission_details=lambda experiment, role, submission_id: calls.append(submission_id) or (True, {}),
    )
    session.cfg["state_file"] = str(tmp_path / "state.json")

    entry = session.get_progress(now=WINDOW_NOW)[0]

    assert calls == []
    assert entry["jobsub_job_id"] == "9@jobsub01.fnal.gov"
    assert entry["subgroup"] == "pro"


def test_get_progress_flags_old_poms_active_submission_as_outside_window():
    session = window_session([
        {"submission_id": 1, "status": "Held", "created": "2026-09-10T00:00:00"},
        {"submission_id": 2, "status": "Running", "created": "2026-09-20T00:00:00"},
    ])

    entries = session.get_progress(now=WINDOW_NOW)

    assert entries[0].get("outside_window") is True
    assert "outside_window" not in entries[1]


def test_set_split_type_sends_cs_split_type_and_resets_last_split(monkeypatch):
    calls = []
    fake_raw_poms_call(monkeypatch, lambda pc, method, **kw: calls.append((method, kw)) or ("Success", 200))
    session = make_session()

    session.set_split_type("new(window=1h,firsttime=100)")

    method, kwargs = calls[0]
    assert method == "update_campaign_stage"
    assert kwargs["campaign_stage"] == 42
    assert kwargs["cs_split_type"] == "new(window=1h,firsttime=100)"
    assert kwargs["cs_last_split"] == 0


def test_set_split_type_raises_on_failure(monkeypatch):
    fake_raw_poms_call(monkeypatch, ("some real error text", 500))
    session = make_session()

    with pytest.raises(RuntimeError, match="some real error text"):
        session.set_split_type("new(window=1h)")


def test_launch_log_returns_lines_for_submission(monkeypatch):
    calls = []
    body = json.dumps({"lines": ["line one\n", "line two\n"], "do_refresh": 3})
    fake_raw_poms_call(monkeypatch, lambda pc, method, **kw: calls.append((method, kw)) or (body, 200))
    session = make_session()

    lines, still_writing = session.launch_log(555)

    method, kwargs = calls[0]
    assert method == "list_launch_file"
    assert kwargs["campaign_stage_id"] == 42
    assert kwargs["submission_id"] == 555
    assert kwargs["fmt"] == "json"
    assert lines == ["line one\n", "line two\n"]
    assert still_writing is True


def test_launch_log_reports_finished_file(monkeypatch):
    body = json.dumps({"lines": ["done\n"], "do_refresh": 0})
    fake_raw_poms_call(monkeypatch, (body, 200))

    assert make_session().launch_log(555) == (["done\n"], False)


def test_launch_log_raises_with_body_on_failure(monkeypatch):
    fake_raw_poms_call(monkeypatch, ("real error text", 500))

    with pytest.raises(RuntimeError, match="real error text"):
        make_session().launch_log(555)


def _follow_session(monkeypatch, launch_log_results):
    """Session whose first jobsub-id poll misses, then hits; launch_log() yields launch_log_results in order."""
    fake_raw_poms_call(monkeypatch, (REAL_LAUNCH_JOBS_URL, 303))
    ids = iter([None, "12345@jobsub01"])
    session = make_session(cfg=make_cfg(follow_launch=True))
    monkeypatch.setattr(session, "_poll_submission", lambda submission_id: (next(ids), None))
    results = iter(launch_log_results)
    monkeypatch.setattr(session, "launch_log", lambda submission_id: next(results))
    return session


def test_submit_next_slice_prints_only_new_launch_lines_when_following(monkeypatch, capsys):
    session = _follow_session(monkeypatch, [(["a\n", "b\n"], True), (["a\n", "b\n", "c\n"], False)])

    assert session.submit_next_slice() == "555"

    assert capsys.readouterr().out == "a\nb\nc\n"


def test_submit_next_slice_survives_launch_log_failure_when_following(monkeypatch, capsys):
    session = _follow_session(monkeypatch, [])  # next() raises StopIteration -> any exception

    assert session.submit_next_slice() == "555"


def test_submit_next_slice_does_not_fetch_launch_log_by_default(monkeypatch):
    fake_raw_poms_call(monkeypatch, (REAL_LAUNCH_JOBS_URL, 303))
    session = make_session()

    def boom(submission_id):
        raise AssertionError("launch_log must not be called without follow_launch")

    monkeypatch.setattr(session, "launch_log", boom)
    assert session.submit_next_slice() == "555"


# Real shape (confirmed live, 2026-11-15, submission 3181392): the current
# Status is the last `history` entry's status_id, named by `statusmap`.
STATUSMAP = {"1000": "New", "2000": "LaunchFailed", "4000": "Running"}


def details_with_status(*status_ids, jobsub_job_id=None):
    return True, {
        "submission": {"jobsub_job_id": jobsub_job_id},
        "history": [{"status_id": s} for s in status_ids],
        "statusmap": STATUSMAP,
    }


def test_submit_next_slice_raises_launch_failed_instead_of_polling_forever(monkeypatch):
    calls = []
    fake_raw_poms_call(monkeypatch, (REAL_LAUNCH_JOBS_URL, 303))
    session = make_session(
        submission_details=lambda experiment, role, submission_id: calls.append(submission_id)
        or details_with_status(1000, 2000),
    )

    with pytest.raises(poms_session.LaunchFailed, match="555"):
        session.submit_next_slice()

    assert calls == ["555"]


def test_submit_next_slice_keeps_polling_while_the_submission_is_new(monkeypatch):
    answers = iter([
        details_with_status(1000),
        details_with_status(1000, 4000, jobsub_job_id="71717566@jobsub03.fnal.gov"),
    ])
    fake_raw_poms_call(monkeypatch, (REAL_LAUNCH_JOBS_URL, 303))
    session = make_session(submission_details=lambda experiment, role, submission_id: next(answers))

    assert session.submit_next_slice() == "555"


# Real launch log of a launch on an empty dataset (submission 3181392, 2026-11-15).
EMPTY_DATASET_LOG = [
    "Doing Prelaunch\n",
    "Using SAM Consumer\n",
    "Ignoring launch request on empty dataset\n",
    "01:29:16.701051076\n",
    "== completed: 3336429 ==\n",
]


def _failed_launch_session(monkeypatch, launch_log_results):
    fake_raw_poms_call(monkeypatch, (REAL_LAUNCH_JOBS_URL, 303))
    session = make_session(
        submission_details=lambda experiment, role, submission_id: details_with_status(1000, 2000),
    )
    results = iter(launch_log_results)
    monkeypatch.setattr(session, "launch_log", lambda submission_id: next(results))
    return session


def test_launch_failed_with_empty_dataset_log_raises_empty_dataset(monkeypatch):
    session = _failed_launch_session(monkeypatch, [(EMPTY_DATASET_LOG, False)])

    with pytest.raises(poms_session.EmptyDataset):
        session.submit_next_slice()


def test_launch_failed_without_the_marker_at_the_end_is_a_plain_launch_failed(monkeypatch):
    other = [
        "Ignoring launch request on empty dataset\n", "retrying\n", "token expired\n",
        "01:29:16.701051076\n", "== completed: 1 ==\n",
    ]
    session = _failed_launch_session(monkeypatch, [(other, False)])

    with pytest.raises(poms_session.LaunchFailed) as excinfo:
        session.submit_next_slice()

    assert not isinstance(excinfo.value, poms_session.EmptyDataset)


def test_launch_failed_with_unreadable_launch_log_is_a_plain_launch_failed(monkeypatch):
    session = _failed_launch_session(monkeypatch, [])  # next() raises StopIteration -> any exception

    with pytest.raises(poms_session.LaunchFailed) as excinfo:
        session.submit_next_slice()

    assert not isinstance(excinfo.value, poms_session.EmptyDataset)


def test_launch_failed_waits_for_the_launch_log_to_finish_writing(monkeypatch):
    session = _failed_launch_session(
        monkeypatch, [(EMPTY_DATASET_LOG[:2], True), (EMPTY_DATASET_LOG, False)],
    )

    with pytest.raises(poms_session.EmptyDataset):
        session.submit_next_slice()


def test_submit_next_slice_gives_up_waiting_for_jobsub_job_id(monkeypatch):
    clock = iter(range(0, 100000, 400))
    monkeypatch.setattr(poms_session.time, "monotonic", lambda: next(clock))
    fake_raw_poms_call(monkeypatch, (REAL_LAUNCH_JOBS_URL, 303))
    session = make_session(
        submission_details=lambda experiment, role, submission_id: (True, {"submission": {}, "history": [{"status_id": 1000}], "statusmap": {"1000": "New"}}),
    )

    assert session.submit_next_slice() == "555"


def test_the_jobsub_id_wait_is_300_seconds():
    assert poms_session.JOBSUB_ID_MAX_WAIT_SECONDS == 300


def test_giving_up_on_the_jobsub_id_logs_an_unconfirmed_launch(monkeypatch, caplog):
    clock = iter(range(0, 100000, 400))
    monkeypatch.setattr(poms_session.time, "monotonic", lambda: next(clock))
    fake_raw_poms_call(monkeypatch, (REAL_LAUNCH_JOBS_URL, 303))
    session = make_session(
        submission_details=lambda experiment, role, submission_id: (True, {"submission": {}, "history": [{"status_id": 1000}], "statusmap": {"1000": "New"}}),
    )

    with caplog.at_level(logging.WARNING):
        session.submit_next_slice()

    events = [(r.failure, r.detail, r.submission_id) for r in caplog.records if hasattr(r, "failure")]
    assert events == [("unconfirmed_launch", "no jobsub_job_id after 300s", "555")]


def test_resolving_the_stage_id_logs_it_for_the_alert_link(caplog):
    session = make_session()

    with caplog.at_level(logging.INFO):
        assert session.campaign_stage_id == 42
        session.campaign_stage_id

    assert [r.campaign_stage_id for r in caplog.records if hasattr(r, "campaign_stage_id")] == [42]


# --- a launch_jobs call cut off by the proxy (502) ---

# Real body (2026-12-07, campaign_stage_id=27304): the proxy gives up after 5
# minutes; POMS goes on launching and lists the Submission when it is done.
REAL_PROXY_ERROR_BODY = (
    "<html><head><title>502 Proxy Error</title></head><body><h1>Proxy Error</h1>"
    "<p>Reason: <strong>Error reading from remote server</strong></p></body></html>"
)
LAUNCHED_AT = datetime(2026, 12, 7, 20, 39, 12)


def listing(*submissions):
    return lambda experiment, role, campaign_name, stage_name: (True, {"data": {"submissions": list(submissions)}})


def proxied_session(monkeypatch, listings, details=None, cache=None):
    fake_raw_poms_call(monkeypatch, (REAL_PROXY_ERROR_BODY, 502))
    answers = iter(listings)
    session = make_session(
        campaign_stage_submissions=lambda *a: next(answers)(*a),
        submission_details=details or (lambda experiment, role, submission_id: details_with_status(1000, 2000)),
    )
    monkeypatch.setattr(session, "_now", lambda: LAUNCHED_AT)
    session._cache = cache or {}
    return session


def test_after_a_proxy_error_the_new_submission_is_followed_to_launch_failed(monkeypatch):
    old = {"submission_id": 3190953, "created": "2026-12-07T20:10:42", "status": "LaunchFailed"}
    new = {"submission_id": 3190966, "created": "2026-12-07T20:39:12", "status": "LaunchFailed"}
    session = proxied_session(monkeypatch, [listing(old), listing(old, new)], cache={"3190953": {}})

    with pytest.raises(poms_session.LaunchFailed, match="3190966"):
        session.submit_next_slice()


def test_after_a_proxy_error_a_new_submission_with_a_job_id_is_returned(monkeypatch):
    new = {"submission_id": 3190966, "created": "2026-12-07T20:39:13", "status": "Idle"}
    session = proxied_session(
        monkeypatch, [listing(new)],
        details=lambda experiment, role, submission_id: details_with_status(1000, 4000, jobsub_job_id="1@jobsub02.fnal.gov"),
    )

    assert session.submit_next_slice() == "3190966"


def test_a_submission_from_before_the_launch_is_not_taken_for_the_new_one(monkeypatch):
    # Not in the cache (a Test Launch run never reads the window), but older than the launch.
    clock = iter(range(0, 100000, 100))
    monkeypatch.setattr(poms_session.time, "monotonic", lambda: next(clock))
    old = {"submission_id": 3190953, "created": "2026-12-07T20:10:42", "status": "LaunchFailed"}
    session = proxied_session(monkeypatch, [listing(old)] * 10)

    with pytest.raises(RuntimeError, match="no new submission"):
        session.submit_next_slice()


def test_no_new_submission_within_300_seconds_is_an_unconfirmed_launch(monkeypatch, caplog):
    clock = iter(range(0, 100000, 100))
    monkeypatch.setattr(poms_session.time, "monotonic", lambda: next(clock))
    session = proxied_session(monkeypatch, [listing()] * 10)

    with pytest.raises(RuntimeError, match="502"):
        session.submit_next_slice()

    assert [r.failure for r in caplog.records if hasattr(r, "failure")] == ["unconfirmed_launch"]
    assert poms_session.NEW_SUBMISSION_MAX_WAIT_SECONDS == 300
