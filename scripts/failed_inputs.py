"""Failed Inputs: the inputs a window recovery still failed to process, with the
worker and reason, written to <cache_dir>/failed_inputs.tsv; see
docs/adr/0029-record-still-failed-inputs-after-window-recovery.md.

A recovery's Recovery Dataset shrinks as its files are processed, so once the
DAG has finished the files still in it are the inputs that failed. A worker's
.out log names its input (`export PARENT_FILE_SAM=<file>`), which is the only
link from a worker to its input."""

import logging
import os
import re
import shutil
import subprocess

import condor_progress
import state

SECTION = "failed_inputs"
RECOVERY_SECTION = "window_recovery"
HEADER = ["input_file", "recovery_submission", "dag", "worker", "reason", "log_path"]
UNMAPPED_REASON = "unmapped: no log or condor reason"
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILED_WORKERS = os.path.join(REPO_ROOT, "log_analyser", "failed_workers.sh")
# failed_workers.sh's default state dir is <this>/<dag>.
OUT_ROOT = "/tmp/failed_workers"
FETCH_TIMEOUT_SECONDS = 4 * 3600
PARENT_FILE = re.compile(r"^export PARENT_FILE_SAM=(\S+)")


def dag_id(jobsub_job_id):
    """`72931589` from `72931589@jobsub03.fnal.gov`."""
    return jobsub_job_id.split("@")[0].split(".")[0]


def input_of_log(path):
    """The input file a worker's .out log names, or None when it got none
    (a worker SAM refused has an empty `PARENT_FILE_SAM=`)."""
    with open(path, errors="replace") as f:
        for line in f:
            match = PARENT_FILE.match(line)
            if match:
                return match.group(1)
    return None


def _worker_key(worker):
    cluster, _, proc = worker.partition(".")
    return int(cluster), int(proc or 0)


def read_causes(out_dir):
    """worker -> cause column of failed_workers.sh's failed.tsv."""
    return {w: cause for w, (_, cause) in read_table(out_dir).items()}


def read_table(out_dir):
    """worker -> (exit, cause) from failed_workers.sh's failed.tsv."""
    causes = {}
    try:
        with open(os.path.join(out_dir, "failed.tsv")) as f:
            next(f, None)
            for line in f:
                cols = line.rstrip("\n").split("\t")
                if len(cols) >= 5:
                    causes[cols[0]] = (cols[2], cols[4])
    except FileNotFoundError:
        pass
    return causes


def workers_by_input(out_dir):
    """input file -> worker ids (cluster.proc, ascending) whose log names it."""
    found = {}
    logs = os.path.join(out_dir, "logs")
    if not os.path.isdir(logs):
        return found
    for name in os.listdir(logs):
        if not name.endswith(".out"):
            continue
        worker = name[: -len(".out")]
        name_in_log = input_of_log(os.path.join(logs, name))
        if name_in_log:
            found.setdefault(name_in_log, []).append(worker)
    return {f: sorted(w, key=_worker_key) for f, w in found.items()}


def build_rows(files, submission_id, dag, out_dir):
    """One row per still-failed file: the last worker whose log names it, or
    '?' with an unmapped reason."""
    schedd = dag.partition("@")[2]
    at = f"@{schedd}" if schedd else ""
    by_input = workers_by_input(out_dir)
    table = read_table(out_dir)
    causes = {w: cause for w, (_, cause) in table.items()}
    named = {w for workers in by_input.values() for w in workers}
    # A worker that failed without ever getting a file (its log has an empty
    # PARENT_FILE_SAM): a candidate for each unmapped file.
    idle = [f"{w}{at} (exit {code})" for w, (code, _) in table.items() if w not in named and code not in ("0", "-")]
    unmapped = UNMAPPED_REASON + (f"; failed workers with no input file: {', '.join(sorted(idle))}" if idle else "")
    rows = []
    for name in files:
        workers = by_input.get(name)
        if workers:
            worker = workers[-1]
            reason = " ".join((causes.get(worker) or "no cause recorded").split())
            rows.append({"input_file": name, "recovery_submission": submission_id, "dag": dag,
                         "worker": worker + at, "reason": reason, "log_path": ""})
        else:
            rows.append({"input_file": name, "recovery_submission": submission_id, "dag": dag,
                         "worker": "?", "reason": unmapped, "log_path": ""})
    return rows


def keep_logs(rows, out_dir, dest_dir):
    """Copy each mapped row's .out/.err to <dest_dir>/<input file>.{out,err};
    an existing copy is kept. Sets the row's log_path."""
    for row in rows:
        if row["worker"] == "?":
            continue
        for ext in ("out", "err"):
            src = os.path.join(out_dir, "logs", f"{row['worker'].partition('@')[0]}.{ext}")
            dest = os.path.join(dest_dir, f"{row['input_file']}.{ext}")
            if not os.path.isfile(src):
                continue
            os.makedirs(dest_dir, exist_ok=True)
            if os.path.exists(dest):
                logging.info("failed inputs: keeping the earlier %s", dest)
            else:
                shutil.copyfile(src, dest)
            if ext == "out":
                row["log_path"] = dest


def append_rows(path, rows):
    new = not os.path.exists(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as f:
        if new:
            f.write("\t".join(HEADER) + "\n")
        for row in rows:
            f.write("\t".join(str(row[k]) for k in HEADER) + "\n")


def fetch_logs(jobsub_job_id):
    """Run failed_workers.sh --checkall (full fetch, no prompt) into its default
    /tmp/failed_workers/<dag>; returns that dir, or None on failure."""
    try:
        result = subprocess.run(
            [FAILED_WORKERS, "--checkall", jobsub_job_id],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=FETCH_TIMEOUT_SECONDS,
        )
    except (subprocess.SubprocessError, OSError):
        logging.exception("failed inputs: failed_workers.sh failed for %s", jobsub_job_id)
        return None
    if result.returncode != 0:
        logging.error("failed inputs: failed_workers.sh exited %d for %s: %s",
                      result.returncode, jobsub_job_id, (result.stderr or "")[-500:])
        return None
    return os.path.join(OUT_ROOT, dag_id(jobsub_job_id))


def pending(cfg, all_pending):
    """[(window, entry)] of recoveries not yet in the failed_inputs section,
    oldest first: only the newest recovery, or every one with all_pending."""
    done = state.read(cfg, SECTION, {}) or {}
    entries = [
        (w, e) for w, e in (state.read(cfg, RECOVERY_SECTION, {}) or {}).items()
        if e.get("submission_id") and e.get("recovery_dataset")
    ]
    entries.sort(key=lambda we: int(we[1]["submission_id"]))
    if not all_pending:
        entries = entries[-1:]
    return [(w, e) for w, e in entries if str(e["submission_id"]) not in done]


def process(cfg, sam, entry, get_condor_progress=None, fetch=fetch_logs):
    """Record one finished recovery's still-failed inputs. Returns the number
    of rows written, or None when it must be retried (DAG unknown, still
    running, or logs not fetched)."""
    get_condor_progress = get_condor_progress or condor_progress.get_progress
    submission_id = str(entry["submission_id"])
    jobsub_job_id = ((state.read(cfg, "submissions", {}) or {}).get(submission_id) or {}).get("jobsub_job_id")
    if not jobsub_job_id:
        logging.info("failed inputs: no jobsub_job_id cached for %s yet", submission_id)
        return None
    if get_condor_progress(cfg["experiment"], jobsub_job_id).outcome == "live":
        logging.info("failed inputs: recovery %s (%s) still running", submission_id, jobsub_job_id)
        return None
    files = sorted(sam.listFiles(defname=entry["recovery_dataset"]))
    dag = jobsub_job_id
    rows = []
    if files:
        out_dir = fetch(jobsub_job_id)
        if out_dir is None:
            return None
        rows = build_rows(files, submission_id, dag, out_dir)
        keep_logs(rows, out_dir, os.path.join(cfg["cache_dir"], "failed_joblogs"))
        append_rows(os.path.join(cfg["cache_dir"], "failed_inputs.tsv"), rows)
    unmapped = sum(1 for r in rows if r["worker"] == "?")
    done = state.read(cfg, SECTION, {}) or {}
    state.write(cfg, SECTION, {**done, submission_id: {"dag": dag, "failed": len(rows), "unmapped": unmapped}})
    logging.info("failed inputs: recovery %s: %d input(s) still failed (%d unmapped)", submission_id, len(rows), unmapped)
    return len(rows)


def run(cfg, sam, all_pending=False, dry_run=False, **kwargs):
    """Process the pending recoveries; never raises (a failure is logged and
    the next run retries). Returns the submission ids processed."""
    handled = []
    try:
        for window, entry in pending(cfg, all_pending):
            if dry_run:
                logging.info("dry-run: would record the failed inputs of recovery %s (%s)", entry["submission_id"], window)
                continue
            if process(cfg, sam, entry, **kwargs) is not None:
                handled.append(str(entry["submission_id"]))
    except Exception:
        logging.exception("failed inputs: run failed -- will retry next run")
    return handled
