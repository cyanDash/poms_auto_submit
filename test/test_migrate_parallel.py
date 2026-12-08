import importlib.util
import os

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "..", "scripts", "migration", "MIRROR_SCRIPTS",
                    "migrate_sam_files_parallel.py")
spec = importlib.util.spec_from_file_location("migrate_sam_files_parallel", PATH)
processed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(processed)

SCRATCH = {"full_path": "dcache:/pnfs/sbnd/scratch/x/p0", "location": "dcache:/pnfs/sbnd/scratch/x/p0"}
PERSIST = {"full_path": "enstore:/pnfs/sbnd/persistent/x/p0", "location": "enstore:/pnfs/sbnd/persistent/x/p0"}


def md(name, locations=(PERSIST,), **extra):
    return {"file_name": name, "file_id": 7, "process_id": 3, "user": "sbndpro",
            "parents": [{"file_name": "p"}], "locations": list(locations), **extra}


class FakeSam:
    """One SAM database; records every write."""

    def __init__(self, files=(), fail_on=()):
        self.files = {m["file_name"]: m for m in files}
        self.fail_on = set(fail_on)
        self.writes = []

    def getMultipleMetadata(self, names, locations=False):
        return [self.files[n] for n in names if n in self.files]

    def declareFile(self, md):
        if md["file_name"] in self.fail_on:
            raise RuntimeError("boom")
        self.writes.append(("declare", md["file_name"], md))
        self.files[md["file_name"]] = {**md, "locations": []}

    def modifyFileMetadata(self, name, md):
        self.writes.append(("modify", name, md))

    def addFileLocation(self, name, location):
        self.writes.append(("addloc", name, location))

    def modifyMetadata(self, md):
        self.writes.append(("flag", [m["file_name"] for m in md], md))


def run(source, target, names, **kwargs):
    migrator = processed.Migrator(source, target, "sbnd", **kwargs)
    for chunk in processed.chunks(names, 100):
        migrator.migrate_chunk(chunk)
    return migrator


def kinds(sam):
    return [w[0] for w in sam.writes]


def test_processs_partition_the_files_without_overlap():
    names = ["file_%d.root" % i for i in range(500)]
    owners = [[n for n in names if processed.in_process(n, k, 4)] for k in range(4)]
    assert sorted(sum(owners, [])) == sorted(names)
    assert all(len(o) > 80 for o in owners)


@pytest.mark.parametrize("text", ["4/4", "-1/4", "0/0", "x"])
def test_bad_process_is_refused(text):
    with pytest.raises(ValueError):
        processed.parse_process(text)


def test_chunks_are_sized_and_complete():
    assert [len(c) for c in processed.chunks(list(range(250)), 100)] == [100, 100, 50]


def test_new_file_is_declared_without_parents_and_its_location_copied_then_flagged():
    source, target = FakeSam([md("a.root")]), FakeSam()
    migrator = run(source, target, ["a.root"])
    assert kinds(target) == ["declare", "addloc"]
    declared = target.writes[0][2]
    for dropped in ("parents", "file_id", "process_id", "locations"):
        assert dropped not in declared
    assert declared["sbn.experiment"] == "sbnd" and declared["loc.scratch"] == 0
    assert target.writes[1][2] == PERSIST["location"]
    assert kinds(source) == ["flag"] and source.writes[0][2] == [{"file_name": "a.root", "sbn.migrate": 0}]
    assert (migrator.declared, migrator.locations, migrator.migrated, migrator.failed) == (1, 1, 1, 0)


def test_file_already_in_sbn_with_its_location_is_only_flagged():
    sbn_copy = {**md("a.root"), "sbn.experiment": "sbnd", "loc.scratch": 0}
    source, target = FakeSam([md("a.root")]), FakeSam([sbn_copy])
    run(source, target, ["a.root"])
    assert target.writes == []
    assert kinds(source) == ["flag"]


def test_changed_field_updates_the_sbn_copy_but_never_the_user():
    sbn_copy = {**md("a.root", user="someone", extra_field=1), "sbn.experiment": "sbnd", "loc.scratch": 0}
    source, target = FakeSam([md("a.root", extra_field=2)]), FakeSam([sbn_copy])
    run(source, target, ["a.root"])
    assert kinds(target) == ["modify"]
    assert target.writes[0][2] == {"extra_field": 2}


def test_scratch_location_is_skipped_unless_asked():
    source = FakeSam([md("a.root", locations=[SCRATCH])])
    target = FakeSam()
    run(source, target, ["a.root"])
    assert kinds(target) == ["declare"]
    target = FakeSam()
    run(source, target, ["a.root"], include_scratch=True)
    assert kinds(target) == ["declare", "addloc"]


def test_dry_run_reads_but_writes_nothing():
    source, target = FakeSam([md("a.root")]), FakeSam()
    migrator = run(source, target, ["a.root"], dry_run=True)
    assert source.writes == [] and target.writes == []
    assert migrator.migrated == 1


def test_failing_file_is_skipped_unflagged_and_counted(monkeypatch, capsys):
    monkeypatch.setattr(processed.time, "sleep", lambda s: None)
    source = FakeSam([md("a.root"), md("b.root")])
    target = FakeSam(fail_on=["a.root"])
    migrator = run(source, target, ["a.root", "b.root"])
    assert source.writes[0][1] == ["b.root"]
    assert migrator.failed == 1 and migrator.migrated == 1
    assert "Unable to migrate file a.root" in capsys.readouterr().out


def test_file_missing_in_source_is_a_failure():
    migrator = run(FakeSam(), FakeSam(), ["gone.root"])
    assert migrator.failed == 1 and migrator.migrated == 0


def test_log_lines_match_what_the_orchestrator_and_handoff_count(capsys):
    run(FakeSam([md("a.root")]), FakeSam(), ["a.root"])
    out = capsys.readouterr().out
    assert out.count("Setting parameter sbn.migrate to 0") == 1
    assert "File not mirrored" not in out and "sbn.migrate field error" not in out


def test_short_md5_is_padded(capsys):
    source = FakeSam([md("a.root", checksum=["md5:abc", "adler32:1"])])
    target = FakeSam()
    run(source, target, ["a.root"])
    assert target.writes[0][2]["checksum"] == ["md5:" + "0" * 29 + "abc", "adler32:1"]
