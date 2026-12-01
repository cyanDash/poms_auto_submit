import configparser
import logging

import pytest

import alert
from helpers import make_cfg, use_fake_smtp


def parse(text):
    parser = configparser.ConfigParser()
    parser.read_string(text)
    return parser


def make_alerter(tmp_path, to="me@x.org", runs=2):
    log = tmp_path / "poms_auto_submit.log"
    log.write_text("".join(f"===== poms_auto_submit run start =====\nrun {i} line\n===== poms_auto_submit run end =====\n" for i in range(runs)))
    return alert.Alerter(parse(f"[email]\nto = {to}\n"), make_cfg(log_file=str(log)))


@pytest.fixture(autouse=True)
def detach_alerters():
    yield
    root = logging.getLogger()
    for handler in [h for h in root.handlers if isinstance(h, alert.Alerter)]:
        root.removeHandler(handler)


def test_no_email_section_key_or_value_means_no_recipient(monkeypatch, tmp_path):
    sent = use_fake_smtp(monkeypatch)
    cfg = make_cfg(log_file=str(tmp_path / "x.log"))

    for text in ("[poms]\na = 1\n", "[email]\nother = 1\n", "[email]\nto =   \n"):
        assert alert.Alerter(parse(text), cfg).report("subject") is False
    assert sent == []


def test_report_mail_names_the_campaign_submission_link_and_the_last_two_runs(monkeypatch, tmp_path):
    sent = use_fake_smtp(monkeypatch)

    assert make_alerter(tmp_path, runs=3).report("no jobsub id", submission_id=3187779) is True

    (host, port, msg), = sent
    assert (host, port) == ("smtp.fnal.gov", 25)
    assert msg["To"] == "me@x.org"
    assert msg["From"] == "poms_auto_submit <noreply@fnal.gov>"
    assert msg["Subject"] == "[poms_auto_submit] test_campaign: no jobsub id"
    body = msg.get_content()
    assert "Campaign: test_campaign" in body and "test_stage" not in body
    assert "https://pomsgpvm02.fnal.gov/poms/submission_details?submission_id=3187779" in body
    assert "run 1 line" in body and "run 2 line" in body and "run 0 line" not in body
    assert body.count("run start") == 2


def test_the_whole_log_is_sent_when_it_holds_fewer_than_two_runs(monkeypatch, tmp_path):
    sent = use_fake_smtp(monkeypatch)

    make_alerter(tmp_path, runs=1).report("x")

    assert "run 0 line" in sent[0][2].get_content()


def test_an_unreadable_log_does_not_stop_the_mail(monkeypatch, tmp_path):
    sent = use_fake_smtp(monkeypatch)
    alerter = make_alerter(tmp_path)
    alerter.log_file = str(tmp_path / "nope.log")

    assert alerter.report("x") is True
    assert "could not read" in sent[0][2].get_content()


def test_without_a_submission_id_or_a_stage_id_there_is_no_link(monkeypatch, tmp_path):
    sent = use_fake_smtp(monkeypatch)

    make_alerter(tmp_path).report("run failed")

    assert "POMS:" not in sent[0][2].get_content()


def test_a_logged_stage_id_gives_the_mail_a_stage_link_when_there_is_no_submission(monkeypatch, tmp_path, caplog):
    caplog.set_level(logging.INFO)
    sent = use_fake_smtp(monkeypatch)
    alerter = make_alerter(tmp_path)
    alerter.activate()

    logging.getLogger().info("resolved", extra={"campaign_stage_id": 27154})
    alerter.report("run failed")

    body = sent[0][2].get_content()
    assert "https://pomsgpvm02.fnal.gov/poms/campaign_stage_info/sbnd/production?campaign_stage_id=27154" in body
    assert "Submission:" not in body


def test_a_log_record_with_an_alert_event_mails_it(monkeypatch, tmp_path):
    sent = use_fake_smtp(monkeypatch)
    make_alerter(tmp_path).activate()

    logging.getLogger().warning("slow", extra={"alert": "no jobsub_job_id after 300s", "submission_id": 555})
    logging.getLogger().warning("an ordinary warning")

    assert [m["Subject"] for _, _, m in sent] == ["[poms_auto_submit] test_campaign: no jobsub_job_id after 300s"]
    assert "submission_id=555" in sent[0][2].get_content()


def test_guard_mails_the_exception_and_reraises(monkeypatch, tmp_path):
    sent = use_fake_smtp(monkeypatch)

    with pytest.raises(RuntimeError):
        with make_alerter(tmp_path).guard("run"):
            raise RuntimeError("boom\nsecond line")

    assert [m["Subject"] for _, _, m in sent] == ["[poms_auto_submit] test_campaign: run failed: RuntimeError: boom"]


def test_guard_sends_nothing_when_the_block_succeeds(monkeypatch, tmp_path):
    sent = use_fake_smtp(monkeypatch)

    with make_alerter(tmp_path).guard("run"):
        pass

    assert sent == []


def test_a_dry_run_mails_nothing(monkeypatch, tmp_path):
    sent = use_fake_smtp(monkeypatch)
    alerter = make_alerter(tmp_path)
    alerter.activate(dry_run=True)

    logging.getLogger().warning("slow", extra={"alert": "x"})
    with pytest.raises(RuntimeError):
        with alerter.guard("run"):
            raise RuntimeError("boom")

    assert alerter.report("y") is False and sent == []


def test_report_never_raises_when_the_relay_is_down(monkeypatch, tmp_path):
    use_fake_smtp(monkeypatch, fail=True)

    assert make_alerter(tmp_path).report("run failed") is False


def test_describe_names_the_exception_and_cuts_a_long_message():
    assert alert.describe(RuntimeError("bad\nsecond line")) == "RuntimeError: bad"
    assert alert.describe(KeyError()) == "KeyError"
    assert len(alert.describe(ValueError("x" * 300))) == 80
