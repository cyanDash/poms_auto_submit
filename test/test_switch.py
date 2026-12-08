import sys

import pytest

import poms_auto_submit as psc

CONFIG_TEMPLATE = """[poms]
experiment = sbnd
campaign_name = test_campaign
campaign_stage_name = test_stage

[decision]
pct_complete_threshold = 80
submit_two_slices = 0
max_splits = 5
input_dataset_template = test_dataset_slice{{n}}
{extra}
"""


def make_config_file(tmp_path, monkeypatch, extra=""):
    # load_config() puts the campaign dir at <ini dir>/../logs/<campaign_name>;
    # a configs/ subdir keeps that inside tmp_path.
    monkeypatch.setenv("POMS_CLIENT_DIR", str(tmp_path))
    config_path = tmp_path / "configs" / "config.ini"
    config_path.parent.mkdir(exist_ok=True)
    config_path.write_text(CONFIG_TEMPLATE.format(extra=extra))
    return config_path


def run_main(config_path, monkeypatch):
    calls = []
    monkeypatch.setattr(psc, "run", lambda cfg, dry_run: calls.append((cfg, dry_run)))
    monkeypatch.setattr(sys, "argv", ["poms_auto_submit.py", "--config", str(config_path)])
    return psc.main(), calls


def test_switch_is_on_with_no_ini_key_and_no_state(tmp_path, monkeypatch):
    config_path = make_config_file(tmp_path, monkeypatch)

    assert psc.load_config(str(config_path))["switch"] is True


def test_main_calls_run_when_switch_on(tmp_path, monkeypatch):
    config_path = make_config_file(tmp_path, monkeypatch)

    result, calls = run_main(config_path, monkeypatch)

    assert result == 0
    assert len(calls) == 1


def test_main_skips_run_once_switch_is_persisted_off(tmp_path, monkeypatch, caplog):
    config_path = make_config_file(tmp_path, monkeypatch)
    psc.persist_switch(psc.load_config(str(config_path)), False)

    with caplog.at_level("INFO"):
        result, calls = run_main(config_path, monkeypatch)

    assert result == 0
    assert calls == []
    assert "switch is off" in caplog.text


def test_persist_switch_never_touches_the_ini(tmp_path, monkeypatch):
    config_path = make_config_file(tmp_path, monkeypatch)
    before = config_path.read_text()

    psc.persist_switch(psc.load_config(str(config_path)), False)

    assert config_path.read_text() == before


def test_old_ini_switch_off_is_honoured_until_state_has_a_value(tmp_path, monkeypatch):
    config_path = make_config_file(tmp_path, monkeypatch, extra="switch = 0")

    result, calls = run_main(config_path, monkeypatch)

    assert result == 0
    assert calls == []


def test_state_file_switch_wins_over_a_stale_ini_value(tmp_path, monkeypatch):
    config_path = make_config_file(tmp_path, monkeypatch, extra="switch = 0")
    psc.persist_switch(psc.load_config(str(config_path)), True)

    _, calls = run_main(config_path, monkeypatch)

    assert len(calls) == 1


def test_main_test_launch_bypasses_switch_and_run(tmp_path, monkeypatch):
    config_path = make_config_file(tmp_path, monkeypatch, extra="test_launch = 1")
    cfg = psc.load_config(str(config_path))
    psc.persist_switch(cfg, False)
    test_launches = []
    monkeypatch.setattr(psc, "run_test_launch", lambda cfg, dry_run: test_launches.append(dry_run))

    result, calls = run_main(config_path, monkeypatch)

    assert result == 0
    assert calls == []
    assert test_launches == [False]


def test_load_config_reads_input_dataset_template(tmp_path, monkeypatch):
    config_path = make_config_file(tmp_path, monkeypatch)

    assert psc.load_config(str(config_path))["input_dataset_template"] == "test_dataset_slice{n}"


def test_load_config_requires_input_dataset_template(tmp_path, monkeypatch):
    config_path = make_config_file(tmp_path, monkeypatch)
    config_path.write_text(config_path.read_text().replace("input_dataset_template = test_dataset_slice{n}\n", ""))

    with pytest.raises(ValueError, match="input_dataset_template"):
        psc.load_config(str(config_path))


def test_load_config_rejects_template_without_slice_placeholder(tmp_path, monkeypatch):
    config_path = make_config_file(tmp_path, monkeypatch)
    config_path.write_text(config_path.read_text().replace("test_dataset_slice{n}", "fixed_name"))

    with pytest.raises(ValueError, match=r"\{n\}"):
        psc.load_config(str(config_path))


def test_full_input_dataset_drops_the_slice_part():
    assert psc.full_input_dataset("mc_x_caf_sbnd_slice{n}_files10000") == "mc_x_caf_sbnd"


def test_load_config_with_recovery_rejects_template_without_slice_part(tmp_path, monkeypatch):
    config_path = make_config_file(tmp_path, monkeypatch, extra="do_recovery = 1")
    config_path.write_text(config_path.read_text().replace("test_dataset_slice{n}", "test_dataset_{n}"))

    with pytest.raises(ValueError, match=r"_slice\{n\}"):
        psc.load_config(str(config_path))


def test_load_config_without_recovery_accepts_template_without_slice_part(tmp_path, monkeypatch):
    config_path = make_config_file(tmp_path, monkeypatch)
    config_path.write_text(config_path.read_text().replace("test_dataset_slice{n}", "test_dataset_{n}"))

    assert psc.load_config(str(config_path))["input_dataset_template"] == "test_dataset_{n}"


# --- alert wiring ----------------------------------------------------------

from helpers import use_fake_smtp

EMAIL = "\n[email]\nto = me@x.org"


def run_with_alerts(tmp_path, monkeypatch, run, extra=EMAIL, *args):
    path = make_config_file(tmp_path, monkeypatch, extra=extra)
    monkeypatch.setattr(psc, "run", run)
    monkeypatch.setattr(sys, "argv", ["poms_auto_submit.py", "--config", str(path), *args])
    return psc.main()


def boom(cfg, dry_run):
    raise RuntimeError("boom")


def test_config_builds_the_alerter_from_the_email_section(tmp_path, monkeypatch):
    path = make_config_file(tmp_path, monkeypatch, extra=EMAIL)
    assert psc.load_config(str(path))["alert"].to == "me@x.org"


def test_config_without_an_email_section_has_no_recipient(tmp_path, monkeypatch):
    assert psc.load_config(str(make_config_file(tmp_path, monkeypatch)))["alert"].to == ""


def test_a_crashed_run_mails_the_exception(tmp_path, monkeypatch):
    sent = use_fake_smtp(monkeypatch)

    assert run_with_alerts(tmp_path, monkeypatch, boom) == 1
    assert [m["Subject"] for _, _, m in sent] == ["[poms_auto_submit] test_campaign: run failed: RuntimeError: boom"]


def test_a_clean_run_mails_nothing(tmp_path, monkeypatch):
    sent = use_fake_smtp(monkeypatch)

    assert run_with_alerts(tmp_path, monkeypatch, lambda cfg, dry_run: None) == 0
    assert sent == []


def test_a_crashed_dry_run_mails_nothing(tmp_path, monkeypatch):
    sent = use_fake_smtp(monkeypatch)

    run_with_alerts(tmp_path, monkeypatch, boom, EMAIL, "--dry-run")
    assert sent == []


def test_a_crash_with_no_recipient_still_returns_1(tmp_path, monkeypatch):
    sent = use_fake_smtp(monkeypatch)

    assert run_with_alerts(tmp_path, monkeypatch, boom, extra="") == 1
    assert sent == []


def test_main_logs_at_info_so_milestone_events_reach_the_alerter(tmp_path, monkeypatch):
    import logging

    levels = []
    monkeypatch.setattr(logging, "basicConfig", lambda **kwargs: levels.append(kwargs.get("level")))

    run_with_alerts(tmp_path, monkeypatch, lambda cfg, dry_run: None)

    assert levels == [logging.INFO]


def test_main_returns_the_exit_code_of_the_failure_the_run_logged(tmp_path, monkeypatch):
    import logging

    sent = use_fake_smtp(monkeypatch)

    def run(cfg, dry_run):
        logging.getLogger().error("no postscript", extra={"failure": "output_definitions", "detail": "no postscript"})

    assert run_with_alerts(tmp_path, monkeypatch, run) == 10
    assert [m["Subject"] for _, _, m in sent] == ["[poms_auto_submit] test_campaign: output definitions cannot be inferred: no postscript"]


def test_main_returns_0_when_nothing_failed_and_1_on_a_crash(tmp_path, monkeypatch):
    use_fake_smtp(monkeypatch)

    assert run_with_alerts(tmp_path, monkeypatch, lambda cfg, dry_run: None) == 0
    assert run_with_alerts(tmp_path, monkeypatch, boom) == 1


def test_a_skipped_run_leaves_the_failure_streaks_alone(tmp_path, monkeypatch):
    import state

    path = make_config_file(tmp_path, monkeypatch, extra=EMAIL)
    cfg = psc.load_config(str(path))
    state.write(cfg, "failure_streaks", {"poms_unavailable": 2})
    state.write(cfg, "switch", False)
    monkeypatch.setattr(sys, "argv", ["poms_auto_submit.py", "--config", str(path)])

    assert psc.main() == 0
    assert state.read(cfg, "failure_streaks") == {"poms_unavailable": 2}
