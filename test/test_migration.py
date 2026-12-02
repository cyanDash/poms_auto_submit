import os
import shlex
import stat
import subprocess
import sys
import time
import types

import pytest

import migration
import state
from condor_progress import Progress
from campaign_snapshot import CampaignSnapshot
from cleanup import run_cleanup
from helpers import alert_events, duplicated_campaign, failure_modes, make_cfg

HOSTS = migration.HOSTS
DEFS = ["x_reco1_sbnd", "x_caf_sbnd", "x_flatcaf_sbnd"]
GOOD_LOG = "Done Mirroring Dataset!!!!\nFinished Sun Nov 8 18:11:27 CST 2026 exit=0\n"


@pytest.fixture(autouse=True)
def not_on_a_gpvm(monkeypatch):
    monkeypatch.setattr(migration.socket, "gethostname", lambda: "elsewhere.fnal.gov")


@pytest.fixture(autouse=True)
def stub_poms_client(monkeypatch):
    monkeypatch.setitem(sys.modules, "poms_client", types.SimpleNamespace())


class FakeSsh:
    """Launches succeed on every host not in `down`; a launch claims the
    definition the way run_migration_job.sh does, unless claim=False."""

    def __init__(self, down=(), claim=True, down_for=0):
        self.down = set(down)
        self.claim = claim
        self.down_for = down_for  # every host fails this many attempts first
        self.no_token = set()
        # 15-minute load per machine; the default ranks 01 least loaded to 07 most.
        self.loads = {host: 0.1 * i for i, host in enumerate(HOSTS)}
        self.probed = []
        self.launches = []
        self.logs = []
        self.attempts = []
        self.screens = {}

    def __call__(self, host, command):
        words = shlex.split(command)
        if words[0] == "screen" and words[1] == "-ls":
            if host in self.down:
                return 255, ""
            return 1, "".join(f"\t123.{s}\t(Detached)\n" for s in self.screens.get(host, ()))
        if words[0] == "uptime":
            self.probed.append(host)
            if host in self.down:
                return 255, ""
            return 0, f" 12:00:01 up 5 days, 3 users,  load average: 9.00, 5.00, {self.loads[host]:.2f}\n"
        if words[0] == "htgettoken":
            self.attempts.append(host)
            if self.down_for > 0:
                self.down_for -= 1
                return 255, ""
            if host in self.down:
                return 255, ""
            return (1, "no vault token") if host in self.no_token else (0, "")
        assert words[:2] == ["screen", "-dmS"]
        session, definition, log = words[2], words[5], words[6]
        self.launches.append((definition, host))
        self.logs.append(log)
        self.screens.setdefault(host, set()).add(session)
        if self.claim:
            os.symlink(host, f"{log}.claim")
        return 0, ""


class FakeTicket:
    def __init__(self):
        self.renewed = 0

    def renew(self):
        self.renewed += 1


class Counts:
    """`paths` maps a definition to one list of location paths per file."""

    def __init__(self, counts=None, error=None, paths=None, locate_error=None):
        self.counts = counts or {}
        self.error = error
        self.paths = paths or {}
        self.locate_error = locate_error

    def _files(self, defname):
        return self.paths.get(defname, [["/pnfs/sbn/data_add/x"]])

    def listFiles(self, defname=None):
        if self.locate_error:
            raise self.locate_error
        return [f"{defname}_{i}.root" for i in range(len(self._files(defname)))]

    def listFilesAndLocations(self, defname=None):
        return [
            (f"dcache:{path}", f"{defname}_{i}.root", "1")
            for i, paths in enumerate(self._files(defname)) for path in paths
        ]

    def countFiles(self, defname=None):
        if self.error:
            raise self.error
        return self.counts.get(defname, 10)


class DefinitionNotFound(Exception):
    pass


def make_migration_cfg(tmp_path, definitions=DEFS):
    cfg = make_cfg(
        cache_dir=str(tmp_path), state_file=str(tmp_path / "state_my_stage.json"),
        switch=True, do_cleanup=True, do_migration=True, experiment="sbnd",
    )
    state.write(cfg, "output_definitions", [{"name": d, "depth": 1} for d in definitions])
    state.write(cfg, "cleanup", {"finished": True})
    return cfg


def advance(cfg, ssh, sbnd=None, sbn=None, dry_run=False, sleeps=None):
    sleep = (sleeps.append if sleeps is not None else (lambda s: None))
    return migration.advance(
        cfg, dry_run=dry_run, ssh=ssh, ticket=FakeTicket(), sleep=sleep,
        sbnd=sbnd or Counts(), sbn=sbn or Counts(),
    )


def records(cfg):
    return state.read(cfg, "migration", {})


def finish(cfg, definition, text=GOOD_LOG):
    record = records(cfg)[definition]
    with open(record["log"], "w") as f:
        f.write(text)
    return record


# --- host selection ---

def test_one_definition_per_machine_in_order(tmp_path):
    cfg = make_migration_cfg(tmp_path)
    ssh = FakeSsh()
    advance(cfg, ssh)
    assert ssh.launches == list(zip(DEFS, HOSTS[:3]))
    assert all(records(cfg)[d]["status"] == "running" for d in DEFS)


def test_ssh_failure_moves_the_same_definition_to_the_next_machine(tmp_path):
    cfg = make_migration_cfg(tmp_path)
    ssh = FakeSsh(down={HOSTS[0], HOSTS[2]})
    advance(cfg, ssh)
    assert ssh.launches == [(DEFS[0], HOSTS[1]), (DEFS[1], HOSTS[3]), (DEFS[2], HOSTS[4])]


def test_the_three_least_loaded_machines_are_used_least_loaded_first(tmp_path):
    cfg = make_migration_cfg(tmp_path)
    ssh = FakeSsh()
    ssh.loads.update({HOSTS[0]: 4.0, HOSTS[1]: 0.5, HOSTS[2]: 9.0, HOSTS[3]: 0.1, HOSTS[4]: 2.0, HOSTS[5]: 0.3, HOSTS[6]: 7.0})
    advance(cfg, ssh)
    assert ssh.launches == list(zip(DEFS, [HOSTS[3], HOSTS[5], HOSTS[1]]))


def test_every_idle_machine_is_asked_for_its_load_except_the_one_running_the_cron(tmp_path, monkeypatch):
    monkeypatch.setattr(migration.socket, "gethostname", lambda: "sbndgpvm01.fnal.gov")
    cfg = make_migration_cfg(tmp_path)
    ssh = FakeSsh()
    advance(cfg, ssh)
    assert ssh.probed == list(HOSTS[1:])
    assert ssh.launches == list(zip(DEFS, HOSTS[1:4]))


def test_a_machine_running_a_migration_is_not_asked_and_not_chosen(tmp_path):
    cfg = make_migration_cfg(tmp_path, [f"d{i}" for i in range(5)])
    ssh = FakeSsh()
    advance(cfg, ssh)
    ssh.probed.clear()
    advance(cfg, ssh)
    assert ssh.probed == list(HOSTS[3:])
    assert ssh.launches[3:] == [("d3", HOSTS[3]), ("d4", HOSTS[4])]


def test_a_load_that_cannot_be_read_leaves_the_machine_out(tmp_path):
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh()
    plain = ssh.__call__
    ssh2 = lambda host, command: (0, "garbled\n") if command == "uptime" and host == HOSTS[0] else plain(host, command)
    advance(cfg, ssh2)
    assert ssh.launches == [("d1", HOSTS[1])]


def test_no_machine_answering_starts_nothing_and_retries_next_run(tmp_path, caplog):
    cfg = make_migration_cfg(tmp_path)
    ssh = FakeSsh(down=set(HOSTS))
    advance(cfg, ssh)
    assert ssh.launches == [] and records(cfg) == {}
    assert "no machine answered the load check" in caplog.text


def test_machine_without_a_token_is_skipped_at_once(tmp_path):
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh()
    ssh.no_token = {HOSTS[0], HOSTS[1]}
    advance(cfg, ssh)
    assert ssh.launches == [("d1", HOSTS[2])]
    assert records(cfg)["d1"]["host"] == HOSTS[2]


def test_only_machines_that_answer_the_load_check_are_used(tmp_path):
    cfg = make_migration_cfg(tmp_path, ["d1", "d2"])
    ssh = FakeSsh(down=set(HOSTS[:5]) | {HOSTS[6]})  # only 06 is up
    advance(cfg, ssh)
    assert ssh.launches == [("d1", HOSTS[5])]
    assert "d2" not in records(cfg)


def test_keeps_circling_until_submitted_and_pauses_between_failed_passes(tmp_path):
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh(down_for=migration.BEST_MACHINES + 2)
    sleeps = []
    advance(cfg, ssh, sleeps=sleeps)
    assert ssh.launches == [("d1", HOSTS[2])]
    assert sleeps == [migration.FAILED_PASS_WAIT_SECONDS]


def test_failed_pass_renews_the_ticket(tmp_path):
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ticket = FakeTicket()
    migration.advance(
        cfg, ssh=FakeSsh(down_for=migration.BEST_MACHINES), ticket=ticket, sleep=lambda s: None,
        sbnd=Counts(), sbn=Counts(),
    )
    assert ticket.renewed == 1


def test_more_definitions_than_machines_wait_for_a_free_one(tmp_path):
    defs = [f"d{i}" for i in range(9)]
    cfg = make_migration_cfg(tmp_path, defs)
    ssh = FakeSsh()
    advance(cfg, ssh)
    assert [h for _, h in ssh.launches] == list(HOSTS[:3])
    assert "d3" not in records(cfg) and "d8" not in records(cfg)


def test_busy_machine_is_skipped_on_a_later_run(tmp_path):
    cfg = make_migration_cfg(tmp_path, [f"d{i}" for i in range(8)])
    ssh = FakeSsh()
    advance(cfg, ssh)
    finish(cfg, "d2")
    ssh.screens[HOSTS[2]].clear()
    advance(cfg, ssh)
    assert ssh.launches[3:] == [("d3", HOSTS[2]), ("d4", HOSTS[3]), ("d5", HOSTS[4])]


# --- polling ---

def test_running_job_is_left_alone(tmp_path):
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh()
    advance(cfg, ssh)
    advance(cfg, ssh)
    assert len(ssh.launches) == 1
    assert records(cfg)["d1"]["status"] == "running"


def test_unreachable_host_with_a_started_job_stays_running(tmp_path):
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh()
    advance(cfg, ssh)
    ssh.down.add(HOSTS[0])
    advance(cfg, ssh)
    assert len(ssh.launches) == 1
    assert records(cfg)["d1"]["status"] == "running"


def test_job_that_never_claimed_is_relaunched_on_the_next_machine(tmp_path):
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh(claim=False)
    advance(cfg, ssh)
    ssh.screens.clear()
    ssh.claim = True
    advance(cfg, ssh)
    assert ssh.launches == [("d1", HOSTS[0]), ("d1", HOSTS[1])]


def test_screen_gone_after_claim_without_finish_is_failed_and_not_relaunched(tmp_path, caplog):
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh()
    advance(cfg, ssh)
    ssh.screens.clear()
    advance(cfg, ssh)
    advance(cfg, ssh)
    assert len(ssh.launches) == 1
    assert records(cfg)["d1"]["status"] == "failed"
    assert state.read(cfg, "switch") is None
    assert "d1" in caplog.text


def test_claim_names_the_real_host_after_an_ambiguous_ssh_failure(tmp_path):
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh()
    advance(cfg, ssh)
    record = records(cfg)["d1"]
    state.write(cfg, "migration", {"d1": {**record, "host": HOSTS[4]}})
    advance(cfg, ssh)
    assert records(cfg)["d1"]["status"] == "running"
    assert records(cfg)["d1"]["host"] == HOSTS[0]


# --- verification and the switch ---

def test_all_verified_turns_the_switch_off(tmp_path):
    cfg = make_migration_cfg(tmp_path, ["d1", "d2"])
    ssh = FakeSsh()
    advance(cfg, ssh)
    finish(cfg, "d1")
    advance(cfg, ssh)
    assert records(cfg)["d1"]["status"] == "done"
    assert state.read(cfg, "switch") is None
    finish(cfg, "d2")
    advance(cfg, ssh)
    assert state.read(cfg, "switch") is False
    assert cfg["switch"] is False


@pytest.mark.parametrize("text", [
    "Done Mirroring Dataset!!!!\nFinished x exit=1\n",
    "File not mirrored:  -> a.root\nDone Mirroring Dataset!!!!\nFinished x exit=0\n",
    "sbn.migrate field error:  -> a.root\nDone Mirroring Dataset!!!!\nFinished x exit=0\n",
    "Finished x exit=0\n",
])
def test_bad_log_is_failed(tmp_path, text):
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh()
    advance(cfg, ssh)
    finish(cfg, "d1", text)
    advance(cfg, ssh)
    assert records(cfg)["d1"]["status"] == "failed"
    assert state.read(cfg, "switch") is None


@pytest.mark.parametrize("sbnd,sbn", [
    (Counts({"d1": 10}), Counts({"d1": 9})),
    (Counts({"d1": 0}), Counts({"d1": 0})),
    (Counts(), Counts(error=DefinitionNotFound("no such definition"))),
])
def test_count_mismatch_or_missing_definition_is_failed(tmp_path, sbnd, sbn):
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh()
    advance(cfg, ssh)
    finish(cfg, "d1")
    advance(cfg, ssh, sbnd=sbnd, sbn=sbn)
    assert records(cfg)["d1"]["status"] == "failed"


def test_sam_outage_during_verification_retries_next_run(tmp_path):
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh()
    advance(cfg, ssh)
    finish(cfg, "d1")
    advance(cfg, ssh, sbn=Counts(error=OSError("SAM down")))
    assert records(cfg)["d1"]["status"] == "running"
    advance(cfg, ssh)
    assert records(cfg)["d1"]["status"] == "done"


def test_dry_run_writes_nothing_and_starts_nothing(tmp_path):
    cfg = make_migration_cfg(tmp_path)
    ssh = FakeSsh()
    advance(cfg, ssh, dry_run=True)
    assert ssh.attempts == []
    assert records(cfg) == {}
    assert state.read(cfg, "switch") is None


def test_dry_run_does_not_record_a_finished_definition(tmp_path):
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh()
    advance(cfg, ssh)
    finish(cfg, "d1")
    advance(cfg, ssh, dry_run=True)
    assert records(cfg)["d1"]["status"] == "running"
    assert state.read(cfg, "switch") is None


def test_ticket_failure_starts_nothing(tmp_path, caplog):
    cfg = make_migration_cfg(tmp_path)
    ssh = FakeSsh()

    def no_ticket():
        raise migration.TicketError("kinit failed")

    assert migration.advance(cfg, ssh=ssh, ticket_factory=no_ticket, sbnd=Counts(), sbn=Counts()) is False
    assert ssh.attempts == []
    assert "kinit failed" in caplog.text


def test_non_sbnd_experiment_starts_nothing(tmp_path, caplog):
    cfg = make_migration_cfg(tmp_path)
    cfg["experiment"] = "icarus"
    ssh = FakeSsh()
    assert advance(cfg, ssh) is False
    assert ssh.attempts == []


# --- files must be off scratch before launch ---

SCRATCH = "/pnfs/sbnd/scratch/users/sbndpro/x"
PERSISTENT = "/pnfs/sbnd/persistent/users/sbndpro/x"


def test_definition_on_scratch_is_held_and_the_others_start(tmp_path, caplog):
    cfg = make_migration_cfg(tmp_path, ["d1", "d2"])
    ssh = FakeSsh()
    assert advance(cfg, ssh, sbnd=Counts(paths={"d1": [[SCRATCH], [SCRATCH]]})) is False
    assert ssh.launches == [("d2", HOSTS[0])]
    assert "d1" not in records(cfg)
    assert "2 of 2 file(s) are only on scratch" in caplog.text
    assert state.read(cfg, "switch") is None


def test_one_scratch_only_file_holds_the_whole_definition(tmp_path):
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh()
    advance(cfg, ssh, sbnd=Counts(paths={"d1": [[PERSISTENT], [SCRATCH]]}))
    assert ssh.attempts == []


def test_file_on_both_scratch_and_persistent_can_start(tmp_path):
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh()
    advance(cfg, ssh, sbnd=Counts(paths={"d1": [[SCRATCH, PERSISTENT]]}))
    assert ssh.launches == [("d1", HOSTS[0])]


def test_held_definition_starts_once_moved_to_persistent(tmp_path):
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh()
    advance(cfg, ssh, sbnd=Counts(paths={"d1": [[SCRATCH]]}))
    advance(cfg, ssh, sbnd=Counts(paths={"d1": [[PERSISTENT]]}))
    assert ssh.launches == [("d1", HOSTS[0])]


def test_empty_definition_is_held(tmp_path):
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh()
    assert advance(cfg, ssh, sbnd=Counts(paths={"d1": []})) is False
    assert ssh.attempts == []


def test_sam_error_during_the_location_check_holds_and_retries(tmp_path):
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh()
    assert advance(cfg, ssh, sbnd=Counts(locate_error=OSError("SAM down"))) is False
    assert ssh.attempts == []
    advance(cfg, ssh)
    assert ssh.launches == [("d1", HOSTS[0])]


def test_dry_run_reports_a_held_definition(tmp_path, caplog):
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh()
    assert advance(cfg, ssh, sbnd=Counts(paths={"d1": [[SCRATCH]]}), dry_run=True) is False
    assert "only on scratch" in caplog.text
    assert "would start" not in caplog.text
    assert records(cfg) == {}


def test_started_definition_is_not_rechecked(tmp_path):
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh()
    advance(cfg, ssh)
    advance(cfg, ssh, sbnd=Counts(paths={"d1": [[SCRATCH]]}))
    assert records(cfg)["d1"]["status"] == "running"


# --- gating ---

def snapshot(cfg):
    return CampaignSnapshot(cfg, [], lambda *a: None)


def test_migration_ready_after_cleanup_finished(tmp_path):
    cfg = make_migration_cfg(tmp_path)
    cfg.update(max_splits=5, last_split=5)
    assert snapshot(cfg).migration_ready() is True


@pytest.mark.parametrize("change", [
    {"do_migration": False}, {"last_split": 4},
])
def test_migration_not_ready(tmp_path, change):
    cfg = make_migration_cfg(tmp_path)
    cfg.update(max_splits=5, last_split=5)
    cfg.update(change)
    assert snapshot(cfg).migration_ready() is False


def test_migration_waits_for_cleanup_to_finish(tmp_path):
    cfg = make_migration_cfg(tmp_path)
    cfg.update(max_splits=5, last_split=5)
    state.write(cfg, "cleanup", {"finished": False})
    assert snapshot(cfg).migration_ready() is False


def test_finished_cleanup_does_not_run_again_when_migration_is_on(tmp_path):
    cfg = make_migration_cfg(tmp_path)
    cfg.update(max_splits=5, last_split=5, do_recovery=False)
    assert CampaignSnapshot(cfg, [{"submission_id": 1}], lambda *a: None).cleanup_ready() is False


def test_cleanup_leaves_the_switch_on_when_migration_is_on(tmp_path):
    cfg = make_migration_cfg(tmp_path, ["x_reco1_sbnd", "x_larcvreco1_sbnd"])
    state.write(cfg, "cleanup", {})
    assert run_cleanup(cfg, None, sam=duplicated_campaign()) is True
    assert state.read(cfg, "cleanup")["finished"] is True
    assert cfg["switch"] is True
    assert state.read(cfg, "switch") is None


# --- the remote job script ---

def _fake_bin(path, name, body):
    tool = path / name
    tool.write_text("#!/bin/bash\n" + body)
    tool.chmod(tool.stat().st_mode | stat.S_IEXEC)


def _run_job(tmp_path, htgettoken_rc=0):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    _fake_bin(bin_dir, "htgettoken", f"exit {htgettoken_rc}\n")
    _fake_bin(bin_dir, "hostname", "echo gpvm.test\n")
    refresh_pid = tmp_path / "refresh.pid"
    (mirror / "refresh_token_loop.sh").write_text(f"echo $$ > {refresh_pid}.tmp; mv {refresh_pid}.tmp {refresh_pid}; sleep 30\n")
    (mirror / "run_migration.sh").write_text(
        f'until [ -s {refresh_pid} ]; do sleep 0.05; done; echo "$1 ran" >> "$2"\n'
    )
    log = tmp_path / "d1.log"
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "MIRROR_DIR": str(mirror)}
    job = os.path.join(os.path.dirname(migration.__file__), "run_migration_job.sh")
    result = subprocess.run(["bash", job, "d1", str(log)], env=env, timeout=20)
    return result, log


def test_job_claims_with_its_host_and_runs_the_migration(tmp_path):
    result, log = _run_job(tmp_path)
    assert result.returncode == 0
    assert os.readlink(f"{log}.claim") == "gpvm.test"
    assert log.read_text() == "d1 ran\n"
    refresh_pid = int((tmp_path / "refresh.pid").read_text())
    for _ in range(40):
        if not os.path.exists(f"/proc/{refresh_pid}"):
            break
        time.sleep(0.05)
    assert not os.path.exists(f"/proc/{refresh_pid}")


def test_job_without_a_token_does_not_claim(tmp_path):
    result, log = _run_job(tmp_path, htgettoken_rc=1)
    assert result.returncode != 0
    assert not os.path.lexists(f"{log}.claim")
    assert not log.exists()


def test_job_refuses_an_already_claimed_definition(tmp_path):
    os.symlink("other.host", tmp_path / "d1.log.claim")
    result, log = _run_job(tmp_path)
    assert result.returncode != 0
    assert os.readlink(f"{log}.claim") == "other.host"
    assert not log.exists()


# --- alerts: failures and the everything-done mail ---

def test_everything_done_is_mailed_when_the_last_definition_is_verified_before_the_switch_goes_off(tmp_path, caplog):
    caplog.set_level("INFO")
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh()
    advance(cfg, ssh)
    assert alert_events(caplog) == []
    finish(cfg, "d1")

    advance(cfg, ssh)

    assert alert_events(caplog) == ["everything done: migration verified, switch turning off"]
    assert state.read(cfg, "switch") is False


def test_cleanup_with_migration_on_does_not_mail_everything_done(tmp_path, caplog):
    caplog.set_level("INFO")
    cfg = make_migration_cfg(tmp_path, ["x_reco1_sbnd", "x_larcvreco1_sbnd"])
    state.write(cfg, "cleanup", {})

    run_cleanup(cfg, None, sam=duplicated_campaign())

    assert alert_events(caplog) == []


def test_a_failed_definition_is_a_migration_failure(tmp_path, caplog):
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh()
    advance(cfg, ssh)
    finish(cfg, "d1", "Finished x exit=1\n")

    advance(cfg, ssh)

    assert set(failure_modes(caplog)) == {"migration_failed"}


def test_a_missing_kerberos_ticket_is_a_migration_failure(tmp_path, caplog):
    def no_ticket():
        raise migration.TicketError("kinit failed")

    migration.advance(make_migration_cfg(tmp_path), ssh=FakeSsh(), ticket_factory=no_ticket, sbnd=Counts(), sbn=Counts())

    assert failure_modes(caplog) == ["migration_failed"]


def test_a_non_sbnd_experiment_is_a_migration_failure(tmp_path, caplog):
    cfg = make_migration_cfg(tmp_path)
    cfg["experiment"] = "icarus"

    advance(cfg, FakeSsh())

    assert failure_modes(caplog) == ["migration_failed"]


def test_no_recorded_output_definitions_is_an_output_definitions_failure(tmp_path, caplog):
    cfg = make_migration_cfg(tmp_path)
    state.write(cfg, "output_definitions", [])

    advance(cfg, FakeSsh())

    assert failure_modes(caplog) == ["output_definitions"]


def test_a_definition_held_on_scratch_is_a_migration_held_event(tmp_path, caplog):
    cfg = make_migration_cfg(tmp_path, ["d1"])

    advance(cfg, FakeSsh(), sbnd=Counts(paths={"d1": [[SCRATCH]]}))

    assert failure_modes(caplog) == ["migration_held"]


def test_a_sam_error_checking_locations_is_a_sam_failure(tmp_path, caplog):
    cfg = make_migration_cfg(tmp_path, ["d1"])

    advance(cfg, FakeSsh(), sbnd=Counts(locate_error=OSError("SAM down")))

    assert failure_modes(caplog) == ["sam_error"]


def test_migration_without_cleanup_follows_recovery_directly(tmp_path, caplog):
    cfg = make_migration_cfg(tmp_path)
    cfg.update(do_cleanup=False, do_recovery=True, max_splits=5, last_split=5)
    state.write(cfg, "cleanup", None)
    state.write(cfg, "recovery_handled", True)
    submissions = [{"submission_id": 1, "status": "Completed"}]
    finished = lambda *a: Progress("finished", 100.0)

    assert CampaignSnapshot(cfg, submissions, finished).migration_ready() is True
    assert failure_modes(caplog) == []


def test_migration_without_cleanup_waits_for_recovery(tmp_path):
    cfg = make_migration_cfg(tmp_path)
    cfg.update(do_cleanup=False, do_recovery=True, max_splits=5, last_split=5)
    state.write(cfg, "cleanup", None)
    submissions = [{"submission_id": 1, "status": "Completed"}]

    assert CampaignSnapshot(cfg, submissions, lambda *a: Progress("finished", 100.0)).migration_ready() is False


def test_migration_without_cleanup_needs_no_recovery_when_recovery_is_off(tmp_path):
    cfg = make_migration_cfg(tmp_path)
    cfg.update(do_cleanup=False, do_recovery=False, max_splits=5, last_split=5)
    state.write(cfg, "cleanup", None)
    submissions = [{"submission_id": 1, "status": "Completed"}]

    assert CampaignSnapshot(cfg, submissions, lambda *a: Progress("finished", 100.0)).migration_ready() is True


def test_migration_without_cleanup_waits_for_the_last_submission_to_finish(tmp_path):
    cfg = make_migration_cfg(tmp_path)
    cfg.update(do_cleanup=False, do_recovery=False, max_splits=5, last_split=5)
    state.write(cfg, "cleanup", None)
    submissions = [{"submission_id": 1, "status": "Running", "jobsub_job_id": "1@s"}]

    assert CampaignSnapshot(cfg, submissions, lambda *a: Progress("live", 60.0)).migration_ready() is False


def test_migration_without_cleanup_does_not_start_before_any_submission(tmp_path):
    cfg = make_migration_cfg(tmp_path)
    cfg.update(do_cleanup=False, do_recovery=False, max_splits=5, last_split=5)
    state.write(cfg, "cleanup", None)

    assert snapshot(cfg).migration_ready() is False


def test_the_job_gets_an_absolute_log_path_when_cache_dir_is_relative(tmp_path, monkeypatch):
    # The job starts over ssh in the remote home directory, where a path
    # relative to the repo does not exist (the 2026-12-01 launches died on it).
    monkeypatch.chdir(tmp_path)
    cfg = make_migration_cfg(tmp_path)
    cfg["cache_dir"] = "configs/../logs/my_stage"
    ssh = FakeSsh()

    advance(cfg, ssh)

    assert ssh.logs and all(os.path.isabs(log) for log in ssh.logs)
    assert all(log.startswith(str(tmp_path / "logs" / "my_stage" / "migration")) for log in ssh.logs)
    assert all(os.path.isabs(r["log"]) for r in records(cfg).values())


# --- migrate_definition.sh: the checks around the mirror scripts ---

FAKE_SAMWEB = '''#!{python}
import json, os, sys
path = os.environ["FAKE_SAM"]
state = json.load(open(path))
args = sys.argv[1:]
open(path + ".calls", "a").write(" ".join(args) + "\\n")
experiment, command, rest = args[1], args[2], args[3:]
files, migrate = state["files"], state["migrate"]
if command == "list-definition-files":
    if "--summary" in rest:
        print("File count:\\t%d" % len(files))
    else:
        print("\\n".join(files))
elif command == "list-files":
    dim = rest[0]
    if dim.startswith("file_name "):
        wanted = dim[len("file_name "):].split(",")
        have = state["in_sbn"] if experiment == "sbn" else files
        print("\\n".join(n for n in wanted if n in have))
    elif dim.endswith("and sbn.migrate 0"):
        print("\\n".join(f for f in files if migrate.get(f) == 0))
    elif dim.endswith("and sbn.migrate 1,2"):
        print("\\n".join(f for f in files if migrate.get(f) in (1, 2)))
    elif dim.endswith("minus sbn.migrate 0"):
        print("\\n".join(f for f in files if migrate.get(f) != 0))
    else:
        sys.exit("unexpected dimension: " + dim)
else:
    sys.exit("unexpected command: " + command)
'''

# Stands in for the two mirror scripts: the parallel one mirrors the files of its own process
# (by position, K of N) except those in "skip"; process "fail_process" exits 1.
FAKE_PYTHON = '''#!{python}
import fcntl, json, os, sys
path = os.environ["FAKE_SAM"]
args = sys.argv[1:]
script = os.path.basename(next(a for a in args if a.endswith(".py")))
process = args[args.index("--process") + 1] if "--process" in args else "0/1"
k, n = (int(x) for x in process.split("/"))
open(path + ".calls", "a").write("python %s %s\\n" % (script, process))
if script == "migrate_sam_files_parallel.py":
    print("Checking metadata for file x")
    with open(path + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = json.load(open(path))
        if state.get("fail_process") == k:
            sys.exit(1)
        for i, f in enumerate(state["files"]):
            if i % n == k and f not in state.get("skip", []):
                state["in_sbn"].append(f)
                state["migrate"][f] = 9 if f in state.get("wrong_flag", []) else 0
        json.dump(state, open(path, "w"))
'''


def run_definition_script(tmp_path, files, in_sbn=(), migrate=None, skip=(), wrong_flag=(), env_extra=None, fail_process=None):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    sam = tmp_path / "sam.json"
    sam.write_text(__import__("json").dumps({
        "files": list(files), "in_sbn": list(in_sbn), "migrate": migrate or {},
        "skip": list(skip), "wrong_flag": list(wrong_flag), "fail_process": fail_process,
    }))
    for name, body in (("samweb", FAKE_SAMWEB), ("python3", FAKE_PYTHON)):
        _fake_bin(bin_dir, name, "")
        (bin_dir / name).write_text(body.format(python=sys.executable))
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "MIRROR_DIR": str(tmp_path), "FAKE_SAM": str(sam),
           **(env_extra or {})}
    script = os.path.join(os.path.dirname(migration.__file__), "MIRROR_SCRIPTS", "migrate_definition.sh")
    work = tmp_path / "work"
    work.mkdir()
    result = subprocess.run(
        ["bash", script, "d1"], env=env, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        universal_newlines=True, timeout=30,
    )
    calls = (tmp_path / "sam.json.calls").read_text().splitlines() if (tmp_path / "sam.json.calls").exists() else []
    return result, calls


FILES = [f"f{i}.root" for i in range(5)]


def test_a_clean_definition_is_mirrored_and_its_log_passes_the_orchestrators_checks(tmp_path):
    result, calls = run_definition_script(tmp_path, FILES)

    assert result.returncode == 0, result.stdout
    assert "Done Mirroring Dataset!!!!" in result.stdout
    assert not any(error in result.stdout for error in migration.LOG_ERRORS)
    assert sorted(c for c in calls if "parallel" in c) == [f"python migrate_sam_files_parallel.py {k}/4" for k in range(4)]
    assert "python migrate_sam_definitions.py 0/1" in calls


def test_the_checks_make_a_few_queries_not_one_per_file(tmp_path):
    files = [f"f{i}.root" for i in range(450)]

    result, calls = run_definition_script(tmp_path, files)

    assert result.returncode == 0
    sbn_queries = [c for c in calls if c.startswith("-e sbn list-files")]
    assert len(sbn_queries) == 6  # 3 batches of 200, 200 and 50 files, before and after
    assert not any("count-files" in c or "get-metadata" in c for c in calls)
    assert len(calls) < 25  # the queries, plus the 4 mirror processes and the definition script


def test_files_a_stopped_job_left_in_sbn_do_not_stop_the_job(tmp_path):
    result, calls = run_definition_script(tmp_path, FILES, in_sbn=["f2.root"])

    assert result.returncode == 0, result.stdout
    assert "1 file(s) already in SBN but not flagged" in result.stdout
    assert "File already exists" not in result.stdout


def test_more_unflagged_files_in_sbn_than_a_stopped_job_can_leave_stop_the_job(tmp_path):
    files = [f"f{i}.root" for i in range(450)]

    result, calls = run_definition_script(tmp_path, files, in_sbn=files[:401])

    assert result.returncode == 1
    assert "File already exists in SBN -> f" in result.stdout
    assert "... and 351 more (401 in all)" in result.stdout
    assert not any(c.startswith("python") for c in calls)


def test_a_file_flagged_migrated_but_missing_from_sbn_stops_the_job(tmp_path):
    result, calls = run_definition_script(tmp_path, FILES, migrate={"f1.root": 0})

    assert result.returncode == 1
    assert "File flagged migrated but not in SBN -> f1.root" in result.stdout
    assert not any(c.startswith("python") for c in calls)


def test_a_file_with_sbn_migrate_1_or_2_stops_the_job_before_the_mirror_scripts_run(tmp_path):
    result, calls = run_definition_script(tmp_path, FILES, migrate={"f3.root": 2})

    assert result.returncode == 1
    assert "sbn.migrate is 1 or 2 for file -> f3.root" in result.stdout
    assert not any(c.startswith("python") for c in calls)


def test_a_rerun_after_a_stopped_job_completes_the_definition(tmp_path):
    files = [f"f{i}.root" for i in range(20)]
    done = {f: 0 for f in files[:8]}

    result, calls = run_definition_script(tmp_path, files, in_sbn=files[:8] + files[8:10], migrate=done)

    assert result.returncode == 0, result.stdout
    assert "2 file(s) already in SBN but not flagged" in result.stdout
    assert "File not mirrored" not in result.stdout and "field error" not in result.stdout


def test_a_file_that_did_not_arrive_in_sbn_is_reported_the_way_the_orchestrator_reads(tmp_path):
    result, _ = run_definition_script(tmp_path, FILES, skip=["f1.root"])

    assert "File not mirrored:  -> f1.root" in result.stdout
    assert "File not mirrored" in migration.LOG_ERRORS


def test_a_file_whose_flag_is_not_zero_afterwards_is_reported_the_way_the_orchestrator_reads(tmp_path):
    result, _ = run_definition_script(tmp_path, FILES, wrong_flag=["f4.root"])

    assert "sbn.migrate field error:  -> f4.root" in result.stdout
    assert "sbn.migrate field error" in migration.LOG_ERRORS


def test_many_offending_files_are_counted_not_all_named(tmp_path):
    files = [f"f{i}.root" for i in range(120)]

    result, _ = run_definition_script(tmp_path, files, skip=files)

    named = [line for line in result.stdout.splitlines() if line.startswith("File not mirrored:  -> f")]
    assert len(named) == 50
    assert "File not mirrored:  -> ... and 70 more (120 in all)" in result.stdout


def test_the_processes_split_the_files_and_every_file_is_mirrored_once(tmp_path):
    files = [f"f{i}.root" for i in range(20)]

    result, calls = run_definition_script(tmp_path, files)

    assert result.returncode == 0, result.stdout
    assert "File not mirrored" not in result.stdout
    assert all(line.startswith("[p") for line in result.stdout.splitlines() if "Checking metadata" in line)
    assert len([l for l in result.stdout.splitlines() if l.startswith("[p")]) == 4


@pytest.mark.parametrize("asked, used", [("2", 2), ("1", 1), ("4", 4), ("9", 4), ("0", 4), ("many", 4)])
def test_the_number_of_processes_is_capped_at_four(tmp_path, asked, used):
    result, calls = run_definition_script(tmp_path, FILES, env_extra={"MIGRATE_PROCESSES": asked})

    assert result.returncode == 0, result.stdout
    assert len([c for c in calls if "parallel" in c]) == used


def test_a_failing_process_fails_the_job_before_the_post_checks(tmp_path):
    result, calls = run_definition_script(tmp_path, FILES, fail_process=2)

    assert result.returncode == 1
    assert "A mirror process failed" in result.stdout
    assert "Done Mirroring Dataset!!!!" not in result.stdout
    assert not any("definitions" in c for c in calls)


# --- progress in the hourly log ---

def _log_with_progress(tmp_path, flagged, listed):
    log = tmp_path / "d1.log"
    log.write_text("Checking locations\n" + "[p0] Setting parameter sbn.migrate to 0 in source database\n" * flagged)
    (tmp_path / "d1.list").write_text("".join(f"f{i}.root\n" for i in range(listed)))
    return str(log)


def test_progress_is_the_flagged_files_over_the_definitions_file_count(tmp_path):
    assert migration._describe_progress(_log_with_progress(tmp_path, 1, 8)) == " (12.5%, 1 of 8 files)"
    assert migration._describe_progress(_log_with_progress(tmp_path, 47268, 100866)).startswith(" (46.9%, 47,268 of 100,866")


def test_no_progress_is_shown_before_the_first_file_or_without_a_list(tmp_path):
    assert migration._describe_progress(_log_with_progress(tmp_path, 0, 8)) == ""
    assert migration._describe_progress(str(tmp_path / "missing.log")) == ""
    (tmp_path / "d1.list").unlink()
    assert migration._describe_progress(str(tmp_path / "d1.log")) == ""


def test_the_hourly_log_line_for_a_running_job_shows_its_percentage(tmp_path, caplog):
    import logging
    caplog.set_level(logging.INFO)
    cfg = make_migration_cfg(tmp_path, ["d1"])
    ssh = FakeSsh()
    advance(cfg, ssh)
    log = records(cfg)["d1"]["log"]
    open(log, "w").write("Setting parameter sbn.migrate to 0\n" * 3)
    open(os.path.splitext(log)[0] + ".list", "w").write("a\nb\nc\nd\n")

    advance(cfg, ssh)

    assert "d1: still running on " in caplog.text and "(75.0%, 3 of 4 files)" in caplog.text


# --- the mirror scripts live in this repo ---

SCRIPTS = os.path.dirname(migration.__file__)
MIRROR_SCRIPTS = os.path.join(SCRIPTS, "MIRROR_SCRIPTS")


def test_the_job_runs_the_mirror_scripts_in_this_repo_by_default():
    text = open(os.path.join(SCRIPTS, "run_migration_job.sh")).read()

    assert 'MIRROR_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/MIRROR_SCRIPTS' in text
    for name in ("run_migration.sh", "env.sh", "refresh_token_loop.sh", "migrate_definition.sh",
                 "migrate_sam_files_parallel.py", "SBND2026A_scripts/migrate_sam_definitions.py"):
        assert os.path.exists(os.path.join(MIRROR_SCRIPTS, name)), name


def test_no_script_still_runs_anything_from_the_old_mirror_directory():
    names = [os.path.join(SCRIPTS, "run_migration_job.sh")] + [
        os.path.join(MIRROR_SCRIPTS, n) for n in os.listdir(MIRROR_SCRIPTS) if n.endswith(".sh")
    ]
    for name in names:
        code = [l for l in open(name).read().splitlines() if not l.lstrip().startswith("#")]
        assert not any("sbnd_to_sbn_mirror" in l for l in code), name


def test_the_job_runs_on_the_host_python3_and_the_pinned_samweb_client_not_in_a_container():
    code = {name: open(os.path.join(MIRROR_SCRIPTS, name)).read()
            for name in ("run_migration.sh", "env.sh", "migrate_definition.sh")}

    assert "sam_web_client/v3_6/NULL" in code["env.sh"] and "PYTHONPATH" in code["env.sh"]
    assert 'source "${here}/env.sh"' in code["run_migration.sh"]
    assert 'cd "$(dirname "$log")"' in code["run_migration.sh"]
    assert not any(word in text for text in code.values() for word in ("apptainer", "setup_SBND2026A", "mrbsetenv"))
    assert not [l for l in code["migrate_definition.sh"].splitlines() if l.strip().startswith("python ")]
    assert not os.path.exists(os.path.join(MIRROR_SCRIPTS, "run_migration_container.sh"))


def test_run_migration_logs_the_job_and_ends_with_the_finished_line_the_orchestrator_reads(tmp_path):
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    for name in ("run_migration.sh", "env.sh"):
        (mirror / name).write_text(open(os.path.join(MIRROR_SCRIPTS, name)).read())
    (mirror / "migrate_definition.sh").write_text('echo "ran $1 in $(pwd)"\n[ "$1" = bad ] && exit 3\nexit 0\n')
    work = tmp_path / "logs"
    work.mkdir()

    for definition, code in (("d1", 0), ("bad", 3)):
        log = work / f"{definition}.log"
        subprocess.run(["bash", str(mirror / "run_migration.sh"), definition, str(log)],
                       stdout=subprocess.DEVNULL, timeout=20)
        text = log.read_text()
        assert f"ran {definition} in {work}" in text
        assert migration.FINISHED_RE.match(text.splitlines()[-1])
        assert text.splitlines()[-1].endswith(f"exit={code}")


def test_the_log_names_each_definition_and_host_without_paths_or_loads(tmp_path, caplog):
    import logging
    caplog.set_level(logging.INFO)
    cfg = make_migration_cfg(tmp_path)

    advance(cfg, FakeSsh())

    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("migration:")]
    assert lines == [f"migration: {d}: started on {h}" for d, h in zip(DEFS, HOSTS[:3])]
