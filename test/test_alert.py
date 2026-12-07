import configparser
import logging

import pytest

import alert
import state
from helpers import make_cfg, use_fake_smtp


def parse(text):
    parser = configparser.ConfigParser()
    parser.read_string(text)
    return parser


def make_alerter(tmp_path, to="me@x.org", runs=2):
    log = tmp_path / "poms_auto_submit.log"
    log.write_text("".join(f"===== poms_auto_submit run start =====\nrun {i} line\n===== poms_auto_submit run end =====\n" for i in range(runs)))
    return alert.Alerter(parse(f"[email]\nto = {to}\n"), make_cfg(log_file=str(log)))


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


def make_failing_alerter(tmp_path, monkeypatch):
    sent = use_fake_smtp(monkeypatch)
    alerter = make_alerter(tmp_path)
    alerter._cfg["state_file"] = str(tmp_path / "state.json")
    alerter.activate()
    return alerter, sent


def fail(mode, **extra):
    logging.getLogger().error("trouble", extra={"failure": mode, **extra})


def subjects(sent):
    return [m["Subject"].split(": ", 1)[1] for _, _, m in sent]


def test_a_clean_run_exits_0_and_mails_nothing(monkeypatch, tmp_path):
    alerter, sent = make_failing_alerter(tmp_path, monkeypatch)

    assert alerter.finish() == 0
    assert sent == []


@pytest.mark.parametrize("mode, code", [
    ("crash", 1), ("output_definitions", 10), ("recovery_failed", 11), ("cleanup_failed", 12),
    ("unconfirmed_launch", 13), ("launch_failed", 14), ("migration_failed", 15), ("poms_unavailable", 20), ("sam_error", 21), ("straggler_failed", 22), ("migration_held", 23), ("stalled_jobs", 24),
])
def test_each_failure_mode_has_its_own_exit_code(monkeypatch, tmp_path, mode, code):
    alerter, _ = make_failing_alerter(tmp_path, monkeypatch)

    fail(mode)

    assert alerter.finish() == code


def test_the_lowest_code_wins_when_a_run_has_several_failures(monkeypatch, tmp_path):
    alerter, _ = make_failing_alerter(tmp_path, monkeypatch)

    fail("straggler_failed")
    fail("output_definitions")

    assert alerter.finish() == 10


def test_a_notified_failure_mails_once_at_the_end_of_the_run_with_its_detail(monkeypatch, tmp_path):
    alerter, sent = make_failing_alerter(tmp_path, monkeypatch)

    fail("output_definitions", detail="no postscript found")

    assert sent == []
    alerter.finish()
    assert subjects(sent) == ["output definitions cannot be inferred: no postscript found"]


def test_a_failure_logged_with_an_exception_uses_the_exception_as_detail(monkeypatch, tmp_path):
    alerter, sent = make_failing_alerter(tmp_path, monkeypatch)

    try:
        raise ValueError("bad file")
    except ValueError:
        logging.getLogger().exception("trouble", extra={"failure": "sam_error"})
    alerter.finish()

    assert subjects(sent) == ["SAM error: ValueError: bad file"]


def test_a_persisting_notified_failure_mails_only_on_its_first_run(monkeypatch, tmp_path):
    alerter, sent = make_failing_alerter(tmp_path, monkeypatch)

    for _ in range(3):
        fail("output_definitions")
        alerter.finish()
        alerter.reset()

    assert len(sent) == 1


def test_a_silent_failure_mails_on_its_third_run_in_a_row_only(monkeypatch, tmp_path):
    alerter, sent = make_failing_alerter(tmp_path, monkeypatch)

    counts = []
    for _ in range(5):
        fail("poms_unavailable")
        alerter.finish()
        alerter.reset()
        counts.append(len(sent))

    assert counts == [0, 0, 1, 1, 1]
    assert subjects(sent) == ["POMS unavailable"]


def test_a_clean_run_resets_the_streak(monkeypatch, tmp_path):
    alerter, sent = make_failing_alerter(tmp_path, monkeypatch)

    for outcome in ("poms_unavailable", "poms_unavailable", None, "poms_unavailable", "poms_unavailable"):
        if outcome:
            fail(outcome)
        alerter.finish()
        alerter.reset()

    assert sent == []


def test_the_streak_lives_in_the_state_file(monkeypatch, tmp_path):
    alerter, _ = make_failing_alerter(tmp_path, monkeypatch)

    fail("poms_unavailable")
    alerter.finish()

    assert state.read({"state_file": str(tmp_path / "state.json")}, "failure_streaks") == {"poms_unavailable": 1}


def test_an_unconfirmed_launch_mails_at_once_every_time_with_its_submission(monkeypatch, tmp_path):
    alerter, sent = make_failing_alerter(tmp_path, monkeypatch)

    fail("unconfirmed_launch", detail="no jobsub_job_id after 300s", submission_id=555)
    assert subjects(sent) == ["launch not confirmed: no jobsub_job_id after 300s"]
    assert "submission_id=555" in sent[0][2].get_content()
    alerter.finish()
    alerter.reset()
    fail("unconfirmed_launch", detail="again", submission_id=556)
    alerter.finish()

    assert len(sent) == 2


def test_guard_notes_the_exception_as_a_crash_and_reraises(monkeypatch, tmp_path):
    alerter, sent = make_failing_alerter(tmp_path, monkeypatch)

    with pytest.raises(RuntimeError):
        with alerter.guard("run"):
            raise RuntimeError("boom\nsecond line")

    assert alerter.finish() == 1
    assert subjects(sent) == ["run failed: RuntimeError: boom"]


def test_guard_sends_nothing_when_the_block_succeeds(monkeypatch, tmp_path):
    alerter, sent = make_failing_alerter(tmp_path, monkeypatch)

    with alerter.guard("run"):
        pass

    assert alerter.finish() == 0 and sent == []


def test_an_unknown_failure_mode_counts_as_a_crash(monkeypatch, tmp_path):
    alerter, sent = make_failing_alerter(tmp_path, monkeypatch)

    fail("typo")

    assert alerter.finish() == 1
    assert "typo" in sent[0][2]["Subject"]


def test_every_failure_mode_the_scripts_log_is_in_the_registry():
    import glob, re

    used = set()
    for path in glob.glob("scripts/**/*.py", recursive=True):
        used |= set(re.findall(r'"failure": "([a-z_]+)"', open(path).read()))
    assert used and used <= set(alert.MODES)


def test_a_dry_run_mails_and_records_nothing_but_still_exits_with_the_code(monkeypatch, tmp_path):
    alerter, sent = make_failing_alerter(tmp_path, monkeypatch)
    alerter.dry_run = True

    logging.getLogger().warning("slow", extra={"alert": "x"})
    fail("output_definitions")

    assert alerter.finish() == 10
    assert alerter.report("y") is False and sent == []
    assert not (tmp_path / "state.json").exists()


def test_report_never_raises_when_the_relay_is_down(monkeypatch, tmp_path):
    use_fake_smtp(monkeypatch, fail=True)

    assert make_alerter(tmp_path).report("run failed") is False


def test_describe_names_the_exception_and_cuts_a_long_message():
    assert alert.describe(RuntimeError("bad\nsecond line")) == "RuntimeError: bad"
    assert alert.describe(KeyError()) == "KeyError"
    assert len(alert.describe(ValueError("x" * 300))) == 80


def test_stalled_jobs_mails_only_after_six_runs_in_a_row(monkeypatch, tmp_path):
    alerter, sent = make_failing_alerter(tmp_path, monkeypatch)
    for _ in range(5):
        alerter.reset()
        fail("stalled_jobs", detail="submission 1: 45 job(s) with no progress for the last 5 hour(s). Stop the submission?")
        alerter.finish()
    assert sent == []
    alerter.reset()
    fail("stalled_jobs", detail="submission 1: 45 job(s) with no progress for the last 6 hour(s). Stop the submission?")
    alerter.finish()
    assert subjects(sent) == ["no job progress: submission 1: 45 job(s) with no progress for the last 6 hour(s). Stop the submission?"]
