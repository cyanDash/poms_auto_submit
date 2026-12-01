import json
import logging
import os
import sys
import types

import pytest

import state
from cleanup import run_cleanup
from helpers import FakeSam, alert_events, failure_modes, duplicated_campaign, make_cfg

DEFINITIONS = [{"name": "x_reco1_sbnd", "depth": 1}, {"name": "x_larcvreco1_sbnd", "depth": 1}]
DUPLICATES = {"reco1_101.root", "larcv_101.root", "reco1_201.root", "larcv_201.root"}
INI_TEXT = "[poms]\ncampaign_name = test_campaign\n\n[decision]\ndo_cleanup = 1\n"


class NoCallSession:
    def __getattr__(self, name):
        raise AssertionError(f"unexpected POMS call: {name}")


@pytest.fixture(autouse=True)
def stub_poms_client(monkeypatch):
    # cleanup.py's lazy `from poms_auto_submit import persist_switch` needs
    # the module importable without real CVMFS/poms_client present.
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())


def make_cleanup_cfg(tmp_path, recorded=DEFINITIONS):
    ini = tmp_path / "my_stage.ini"
    ini.write_text(INI_TEXT)
    cfg = make_cfg(
        config_path=str(ini), cache_dir=str(tmp_path),
        state_file=str(tmp_path / "state_my_stage.json"), switch=True, do_cleanup=True,
    )
    if recorded is not None:
        state.write(cfg, "output_definitions", recorded)
    return cfg


def plan_path(cfg):
    return os.path.join(cfg["cache_dir"], "cleanup_plan_my_stage.json")


def assert_switch_still_on(cfg):
    assert cfg["switch"] is True
    assert state.read(cfg, "switch") is None


# --- success ---

def test_successful_cleanup_turns_the_switch_off_in_the_state_file_only(tmp_path):
    cfg = make_cleanup_cfg(tmp_path)
    sam = duplicated_campaign()

    assert run_cleanup(cfg, NoCallSession(), sam=sam) is True

    assert sam.retired == DUPLICATES
    assert state.read(cfg, "switch") is False
    assert cfg["switch"] is False
    assert (tmp_path / "my_stage.ini").read_text() == INI_TEXT


def test_clean_campaign_retires_nothing_and_turns_the_switch_off(tmp_path):
    cfg = make_cleanup_cfg(tmp_path)
    sam = duplicated_campaign()
    sam.retired |= DUPLICATES

    assert run_cleanup(cfg, NoCallSession(), sam=sam) is True

    assert sam.retire_calls == []
    assert state.read(cfg, "switch") is False


def test_file_with_children_outside_the_plan_does_not_keep_the_switch_on(tmp_path, caplog):
    caplog.set_level("INFO")
    cfg = make_cleanup_cfg(tmp_path)
    sam = duplicated_campaign()
    sam.add_child_outside("reco1_101.root", "other_campaign.root")

    assert run_cleanup(cfg, NoCallSession(), sam=sam) is True

    assert "reco1_101.root" not in sam.retired
    assert state.read(cfg, "switch") is False
    assert "1 file(s) left in place, has children outside the plan" in caplog.text


def test_cleanup_removes_no_location_and_touches_nothing_on_disk(tmp_path, monkeypatch):
    cfg = make_cleanup_cfg(tmp_path)
    sam = duplicated_campaign()

    def refuse(*args, **kwargs):
        raise AssertionError("cleanup must not delete files or run commands")

    for target in ("os.remove", "os.unlink", "os.rmdir", "shutil.rmtree", "subprocess.run", "subprocess.Popen"):
        monkeypatch.setattr(target, refuse)

    assert run_cleanup(cfg, NoCallSession(), sam=sam) is True
    assert sam.location_removals == []


# --- definitions ---

def test_nothing_recorded_means_no_cleanup_and_the_switch_stays_on(tmp_path, caplog):
    caplog.set_level("INFO")
    cfg = make_cleanup_cfg(tmp_path, recorded=None)
    sam = duplicated_campaign()

    assert run_cleanup(cfg, NoCallSession(), sam=sam) is False

    assert_switch_still_on(cfg)
    assert sam.retire_calls == []
    assert state.read(cfg, "output_definitions") is None
    assert any(
        "no output definitions recorded" in r.getMessage() and "switch stays on" in r.getMessage()
        for r in caplog.records
    )
    assert not os.path.exists(plan_path(cfg))


def test_old_flat_list_of_names_is_not_trusted(tmp_path):
    cfg = make_cleanup_cfg(tmp_path, recorded=["x_reco1_sbnd", "x_larcvreco1_sbnd"])
    sam = duplicated_campaign()

    assert run_cleanup(cfg, NoCallSession(), sam=sam) is False

    assert_switch_still_on(cfg)
    assert sam.retire_calls == []


def test_missing_sam_client_keeps_the_switch_on(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "samweb_client", None)
    cfg = make_cleanup_cfg(tmp_path)

    assert run_cleanup(cfg, NoCallSession()) is False

    assert_switch_still_on(cfg)


# --- failures ---

def test_apply_failure_keeps_the_switch_on_and_is_retried_next_run(tmp_path, caplog):
    cfg = make_cleanup_cfg(tmp_path)
    sam = duplicated_campaign()
    sam.fail_on_retire = {"reco1_101.root"}

    assert run_cleanup(cfg, NoCallSession(), sam=sam) is False

    assert_switch_still_on(cfg)
    assert "switch stays on" in caplog.text

    sam.fail_on_retire = set()
    assert run_cleanup(cfg, NoCallSession(), sam=sam) is True
    assert sam.retired == DUPLICATES
    assert state.read(cfg, "switch") is False


def test_verification_failure_keeps_the_switch_on_and_names_the_input(tmp_path, caplog):
    cfg = make_cleanup_cfg(tmp_path)
    sam = duplicated_campaign()
    sam.retired.add("gen_2.root")

    assert run_cleanup(cfg, NoCallSession(), sam=sam) is False

    assert_switch_still_on(cfg)
    assert "verification failed for 1 input(s): gen_2.root" in caplog.text
    assert "switch stays on" in caplog.text


# --- dry run ---

def test_dry_run_writes_the_plan_and_retires_nothing(tmp_path, caplog):
    caplog.set_level("INFO")
    cfg = make_cleanup_cfg(tmp_path)
    sam = duplicated_campaign()

    assert run_cleanup(cfg, NoCallSession(), sam=sam, dry_run=True) is True

    with open(plan_path(cfg)) as f:
        plan = json.load(f)
    assert plan["inputs"]["gen_1.root"]["retired"] == {
        "x_larcvreco1_sbnd": ["larcv_101.root"], "x_reco1_sbnd": ["reco1_101.root"],
    }
    assert sam.retire_calls == []
    assert_switch_still_on(cfg)
    assert state.read(cfg, "cleanup") is None
    assert f"dry-run: plan written to {plan_path(cfg)}" in caplog.text
    assert f"cleanup: full paths of the files to retire are listed in {tmp_path}/x_larcvreco1_sbnd_retired_files.txt" in caplog.text


def test_a_verified_cleanup_raises_the_everything_done_alert_before_the_switch_goes_off(tmp_path, caplog):
    caplog.set_level("INFO")
    cfg = make_cleanup_cfg(tmp_path)
    switch_at_alert = []

    class Spy(logging.Handler):
        def emit(self, record):
            if hasattr(record, "alert"):
                switch_at_alert.append(state.read(cfg, "switch"))

    logging.getLogger().addHandler(spy := Spy())
    try:
        assert run_cleanup(cfg, NoCallSession(), sam=duplicated_campaign()) is True
    finally:
        logging.getLogger().removeHandler(spy)

    assert alert_events(caplog) == ["everything done: cleanup verified, switch turning off"]
    assert switch_at_alert != [False]


def test_a_dry_run_or_failed_cleanup_raises_no_done_alert(tmp_path, caplog):
    caplog.set_level("INFO")

    run_cleanup(make_cleanup_cfg(tmp_path), NoCallSession(), sam=duplicated_campaign(), dry_run=True)
    run_cleanup(make_cleanup_cfg(tmp_path, recorded=[]), NoCallSession(), sam=duplicated_campaign())

    assert alert_events(caplog) == []


def test_an_apply_failure_is_a_cleanup_failure(tmp_path, caplog):
    sam = duplicated_campaign()
    sam.fail_on_retire = {"reco1_101.root"}

    assert run_cleanup(make_cleanup_cfg(tmp_path), NoCallSession(), sam=sam) is False
    assert failure_modes(caplog) == ["cleanup_failed"]


def test_a_verification_failure_is_a_cleanup_failure(tmp_path, caplog):
    sam = duplicated_campaign()
    sam.retired.add("gen_2.root")

    assert run_cleanup(make_cleanup_cfg(tmp_path), NoCallSession(), sam=sam) is False
    assert failure_modes(caplog) == ["cleanup_failed"]


def test_a_clean_cleanup_logs_no_failure(tmp_path, caplog):
    run_cleanup(make_cleanup_cfg(tmp_path), NoCallSession(), sam=duplicated_campaign())
    assert failure_modes(caplog) == []


# --- prefetching the metadata cache every hour ---

from cleanup import prefetch

SamSslError = type("SAMWebSSLError", (type("SAMWebConnectionError", (Exception,), {"__module__": "samweb_client._exceptions"}),), {"__module__": "samweb_client._exceptions"})


class ListingForbidden(FakeSam):
    def listFiles(self, *a, **k):
        raise AssertionError("SAM must not be asked")


def cache_rows(cfg):
    with open(os.path.join(cfg["cache_dir"], f"{cfg['campaign_stage_name']}_cleanup_metadata_cache.json")) as f:
        return json.load(f)["rows"]


def test_prefetch_caches_the_metadata_and_logs_nothing(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    cfg = make_cleanup_cfg(tmp_path)

    prefetch(cfg, sam=duplicated_campaign())

    assert len(cache_rows(cfg)) == 8
    assert caplog.records == []


def test_prefetch_does_nothing_without_do_cleanup(tmp_path):
    cfg = make_cleanup_cfg(tmp_path)
    cfg["do_cleanup"] = False

    prefetch(cfg, sam=ListingForbidden())


def test_prefetch_does_nothing_on_a_dry_run(tmp_path):
    prefetch(make_cleanup_cfg(tmp_path), sam=ListingForbidden(), dry_run=True)


def test_prefetch_does_nothing_without_recorded_definitions(tmp_path):
    prefetch(make_cleanup_cfg(tmp_path, recorded=None), sam=ListingForbidden())


def test_prefetch_stops_once_a_plan_exists(tmp_path):
    cfg = make_cleanup_cfg(tmp_path)
    state.write(cfg, "cleanup", {"plan_path": "p.json", "done": [], "finished": False})

    prefetch(cfg, sam=ListingForbidden())


def test_a_failed_prefetch_is_a_sam_error_mail_and_the_run_goes_on(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr("duplicate_cleanup.time.sleep", lambda s: None)
    cfg = make_cleanup_cfg(tmp_path)
    sam = duplicated_campaign()

    def always_drops(names):
        raise SamSslError("SSL error: TLS/SSL connection has been closed (EOF)")

    sam.getMultipleMetadata = always_drops

    prefetch(cfg, sam=sam)

    assert failure_modes(caplog) == ["sam_error"]
    assert "metadata prefetch failed" in caplog.text
