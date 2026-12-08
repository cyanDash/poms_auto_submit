#!/usr/bin/env python3
"""Times each SAM call of the SBN mirror, one file at a time and in batches.

Reads (default) change nothing. --write also declares, locates and flags the
files of --def in SBN/SBND, so only point it at a test dataset.

Usage:
  bench_sam_calls.py --def D --read-slice 200:400 [--write-slice 0:200 --write]
Slices are index ranges into the sorted file list of the definition.
"""
import argparse
import statistics
import sys
import time

import samweb_cli  # noqa: F401  (puts samweb_client on the path like the mirror script)
import samweb_client


failures, errors = {}, {}


def timed(rows, name, call):
    """Run call(); record seconds under name. Returns (ok, result)."""
    start = time.perf_counter()
    try:
        result = call()
        ok = True
    except Exception as error:  # noqa: BLE001 -- a missing file is an expected "error"
        result = error
        ok = False
    elapsed = time.perf_counter() - start
    rows.setdefault(name, []).append(elapsed)
    if not ok:
        failures[name] = failures.get(name, 0) + 1
        errors.setdefault(name, repr(result)[:100])
    return ok, result


def clean(md, experiment):
    """The metadata the mirror script declares in SBN."""
    for key in ("file_id", "process_id", "create_date", "update_date", "update_user",
                "sbn.migrate", "sbnd.genie_tune", "sbnd.genie_tag", "parents"):
        md.pop(key, None)
    md["sbn.experiment"] = experiment
    md["loc.scratch"] = 0
    return md


def report(rows, files_per_call):
    print(f"{'call':46} {'n':>5} {'median ms':>10} {'p95 ms':>9} {'ms/file':>9}")
    for name, values in rows.items():
        values = sorted(values)
        median = statistics.median(values)
        p95 = values[min(len(values) - 1, int(0.95 * len(values)))]
        per_file = files_per_call.get(name, 1)
        print(f"{name:46} {len(values):5d} {median * 1000:10.1f} {p95 * 1000:9.1f} {median * 1000 / per_file:9.2f}"
              + (f"   FAILED {failures[name]}x: {errors[name]}" if name in failures else ""))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--def", dest="definition", required=True)
    parser.add_argument("--experiment", default="sbnd")
    parser.add_argument("--read-slice", default="200:400", help="files absent from SBN, timed read-only")
    parser.add_argument("--write-slice", default="0:200")
    parser.add_argument("--write", action="store_true", help="declare/locate/flag the write slice")
    args = parser.parse_args()

    sbnd = samweb_client.SAMWebClient(experiment=args.experiment)
    sbn = samweb_client.SAMWebClient(experiment="sbn")
    names = sorted(sbnd.listFiles(defname=args.definition))
    lo, hi = (int(x) for x in args.read_slice.split(":"))
    reads = names[lo:hi]
    lo, hi = (int(x) for x in args.write_slice.split(":"))
    writes = names[lo:hi]
    rows, per_file = {}, {}
    print(f"{len(names)} files; read slice {len(reads)}, write slice {len(writes)}")

    # Per-file reads on files that are not in SBN (what the mirror does for a new file).
    for f in reads:
        timed(rows, "1 SBND getMetadata", lambda: sbnd.getMetadata(f))
        timed(rows, "2 SBN getMetadata (absent -> error)", lambda: sbn.getMetadata(f))
        timed(rows, "4 SBND locateFile", lambda: sbnd.locateFile(f))
        timed(rows, "5 SBN locateFile (absent -> error)", lambda: sbn.locateFile(f))

    # Batched reads of the same files.
    for i in range(0, len(reads), 100):
        chunk = reads[i:i + 100]
        n = len(chunk)
        for label, flag in (("", False), (" +locations", True)):
            name = f"B getMultipleMetadata SBND x100{label}"
            timed(rows, name, lambda: sbnd.getMultipleMetadata(chunk, locations=flag))
            per_file[name] = n
            name = f"B getMultipleMetadata SBN x100{label}"
            timed(rows, name, lambda: sbn.getMultipleMetadata(chunk, locations=flag))
            per_file[name] = n
        name = "B locateFiles SBND x100"
        timed(rows, name, lambda: sbnd.locateFiles(chunk))
        per_file[name] = n

    if args.write:
        for f in writes:
            ok, md = timed(rows, "1 SBND getMetadata (write slice)", lambda: sbnd.getMetadata(f))
            md = clean(dict(md), args.experiment)
            timed(rows, "3 SBN declareFile", lambda: sbn.declareFile(md=md))
        for f in writes:
            ok, locs = timed(rows, "4 SBND locateFile (write slice)", lambda: sbnd.locateFile(f))
            timed(rows, "5 SBN locateFile (declared, no location)", lambda: sbn.locateFile(f))
            if ok:
                for loc in locs:
                    timed(rows, "6 SBN addFileLocation", lambda: sbn.addFileLocation(f, loc["location"]))
        # sbn.migrate flag writes: batches of 22 (as the script) and of 100.
        for size in (22, 100):
            chunk_names = writes[:100] if size == 100 else writes[100:122]
            md = [{"file_name": f, "sbn.migrate": 0} for f in chunk_names]
            name = f"7 SBND modifyMetadata x{size}"
            timed(rows, name, lambda: sbnd.modifyMetadata(md))
            per_file[name] = len(md)

    report(rows, per_file)
    return 0


if __name__ == "__main__":
    sys.exit(main())
