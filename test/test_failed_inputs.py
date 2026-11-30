import logging
import os

import pytest

import condor_progress
import failed_inputs
import state
from helpers import make_cfg

DS1 = "run3_x_time_1__2_camp_recovery_campaign"
DS2 = "run3_y_time_3__4_camp_recovery_campaign"
FILE = "data_EventBuilder5_art1_run20761_3_strmBNBLight_20261127T073907.root"
DAG = "72931589@jobsub03.fnal.gov"


class Sam:
    def __init__(self, files):
        self.files = files

    def listFiles(self, defname=None, dimensions=None):
        return list(self.files.get(defname, []))


def live(experiment, jobsub_job_id):
    return condor_progress.Progress("live", 50.0)


def finished(experiment, jobsub_job_id):
    return condor_progress.Progress("finished", 100.0)


def make_out(tmp_path, workers):
    """A failed_workers.sh state dir: workers = {worker: (input or '', cause)}."""
    out = tmp_path / "dag"
    (out / "logs").mkdir(parents=True)
    rows = ["worker\tbucket\texit\tsite\tcause\treport"]
    for worker, (name, cause) in workers.items():
        (out / "logs" / f"{worker}.out").write_text(
            "junk\n" f"export PARENT_FILE_SAM={name} && echo hi\n" "Here is the PARENT_FILE_SAM...\n")
        (out / "logs" / f"{worker}.err").write_text("err of " + worker)
        rows.append(f"{worker}\tall\t1\t-\t{cause}\t-")
    (out / "failed.tsv").write_text("\n".join(rows) + "\n")
    return str(out)


@pytest.fixture
def cfg(tmp_path):
    cache = tmp_path / "logs"
    cache.mkdir()
    c = make_cfg(cache_dir=str(cache), state_file=str(cache / "state_x.json"))
    state.write(c, "window_recovery", {
        "w0": {"recovery_dataset": None},
        "w1": {"recovery_dataset": DS1, "submission_id": "100"},
        "w2": {"recovery_dataset": DS2, "submission_id": "200"},
    })
    state.write(c, "submissions", {"100": {"jobsub_job_id": "1@s"}, "200": {"jobsub_job_id": DAG}})
    return c


def test_default_picks_only_the_newest_recovery(cfg):
    assert [e["submission_id"] for _, e in failed_inputs.pending(cfg, False)] == ["200"]


def test_all_picks_every_unrecorded_recovery_oldest_first(cfg):
    state.write(cfg, "failed_inputs", {"100": {}})
    assert [e["submission_id"] for _, e in failed_inputs.pending(cfg, True)] == ["200"]
    state.write(cfg, "failed_inputs", {})
    assert [e["submission_id"] for _, e in failed_inputs.pending(cfg, True)] == ["100", "200"]


def test_input_of_log_reads_the_export_line_and_empty_means_none(tmp_path):
    a = tmp_path / "a.out"
    a.write_text(f"x\nexport PARENT_FILE_SAM={FILE} && echo\n")
    b = tmp_path / "b.out"
    b.write_text("export PARENT_FILE_SAM= && echo\n")
    assert failed_inputs.input_of_log(str(a)) == FILE
    assert failed_inputs.input_of_log(str(b)) is None


def test_mapped_row_keeps_logs_and_records_state(cfg, tmp_path):
    out = make_out(tmp_path, {"5.0": ("", "409"), "7.0": (FILE, "exit 88 memory")})
    n = failed_inputs.process(cfg, Sam({DS2: [FILE]}), {"submission_id": "200", "recovery_dataset": DS2},
                              get_condor_progress=finished, fetch=lambda j: out)
    assert n == 1
    lines = open(os.path.join(cfg["cache_dir"], "failed_inputs.tsv")).read().splitlines()
    assert lines[0].split("\t") == failed_inputs.HEADER
    cols = lines[1].split("\t")
    assert cols[:5] == [FILE, "200", DAG, "7.0@jobsub03.fnal.gov", "exit 88 memory"]
    kept = os.path.join(cfg["cache_dir"], "failed_joblogs", FILE)
    assert cols[5] == kept + ".out"
    assert open(kept + ".err").read() == "err of 7.0"
    assert state.read(cfg, "failed_inputs")["200"] == {"dag": DAG, "failed": 1, "unmapped": 0}


def test_unmapped_row_when_no_log_names_the_file(cfg, tmp_path):
    out = make_out(tmp_path, {"5.0": ("", "409")})
    failed_inputs.process(cfg, Sam({DS2: [FILE]}), {"submission_id": "200", "recovery_dataset": DS2},
                          get_condor_progress=finished, fetch=lambda j: out)
    cols = open(os.path.join(cfg["cache_dir"], "failed_inputs.tsv")).read().splitlines()[1].split("\t")
    assert cols[3:] == ["?", failed_inputs.UNMAPPED_REASON + "; failed workers with no input file: 5.0@jobsub03.fnal.gov (exit 1)", ""]
    assert not os.path.exists(os.path.join(cfg["cache_dir"], "failed_joblogs"))
    assert state.read(cfg, "failed_inputs")["200"]["unmapped"] == 1


def test_retried_worker_takes_the_last_one(cfg, tmp_path):
    out = make_out(tmp_path, {"7.0": (FILE, "first"), "9.0": (FILE, "second")})
    rows = failed_inputs.build_rows([FILE], "200", DAG, out)
    assert rows[0]["worker"] == "9.0@jobsub03.fnal.gov" and rows[0]["reason"] == "second"


def test_still_running_is_retried_later(cfg):
    n = failed_inputs.process(cfg, Sam({DS2: [FILE]}), {"submission_id": "200", "recovery_dataset": DS2},
                              get_condor_progress=live, fetch=lambda j: pytest.fail("fetched"))
    assert n is None and state.read(cfg, "failed_inputs") is None


def test_empty_dataset_is_handled_without_fetching(cfg):
    n = failed_inputs.process(cfg, Sam({DS2: []}), {"submission_id": "200", "recovery_dataset": DS2},
                              get_condor_progress=finished, fetch=lambda j: pytest.fail("fetched"))
    assert n == 0
    assert state.read(cfg, "failed_inputs")["200"]["failed"] == 0
    assert not os.path.exists(os.path.join(cfg["cache_dir"], "failed_inputs.tsv"))


def test_second_run_is_a_no_op(cfg, tmp_path):
    out = make_out(tmp_path, {"7.0": (FILE, "x")})
    sam = Sam({DS2: [FILE]})
    kw = dict(get_condor_progress=finished, fetch=lambda j: out)
    assert failed_inputs.run(cfg, sam, **kw) == ["200"]
    assert failed_inputs.run(cfg, sam, **kw) == []
    assert len(open(os.path.join(cfg["cache_dir"], "failed_inputs.tsv")).read().splitlines()) == 2


def test_missing_jobsub_id_and_fetch_failure_retry(cfg):
    sam = Sam({DS2: [FILE]})
    entry = {"submission_id": "300", "recovery_dataset": DS2}
    assert failed_inputs.process(cfg, sam, entry, get_condor_progress=finished) is None
    entry = {"submission_id": "200", "recovery_dataset": DS2}
    assert failed_inputs.process(cfg, sam, entry, get_condor_progress=finished, fetch=lambda j: None) is None
    assert state.read(cfg, "failed_inputs") is None


def test_run_never_raises(cfg, caplog):
    def boom(*a, **k):
        raise RuntimeError("x")
    with caplog.at_level(logging.ERROR):
        assert failed_inputs.run(cfg, Sam({}), get_condor_progress=boom) == []
    assert "will retry next run" in caplog.text


def test_dry_run_writes_nothing(cfg):
    assert failed_inputs.run(cfg, Sam({DS2: [FILE]}), dry_run=True, fetch=lambda j: pytest.fail("fetched")) == []
    assert state.read(cfg, "failed_inputs") is None
