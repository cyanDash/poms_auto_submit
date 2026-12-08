"""Mail the operator when a run goes wrong (docs/adr/0025).

One `Alerter` per config, built by `load_config` as `cfg["alert"]`. A script
calls `activate(dry_run)` once its logging is set up, wraps its run in
`guard(name)`, and returns `finish()` as its exit code. Modules that must not
import this one log with `extra=` instead:

    extra={"alert": "<subject>", "submission_id": <id or omitted>}   milestone: mail now
    extra={"failure": "<mode>", "detail": "<text>", "submission_id": <id>}
                                                                     a failure, see MODES
    extra={"campaign_stage_id": <id>}                                 remember for the POMS link

A failure without `detail` takes it from the record's exception. `finish()`
mails each failed mode per its threshold (a streak of runs in the State File
section `failure_streaks`) and returns the lowest exit code among them, or 0.
A dry run, or no `[email] to`, means no mail and no error.
"""

import collections
import contextlib
import logging
import re
import smtplib
from email.message import EmailMessage

import state

SMTP_HOST = "smtp.fnal.gov"
SMTP_PORT = 25
SMTP_TIMEOUT_SECONDS = 20
# Mimecast rejects a sender whose local part is the recipient's own (ADR-0025).
SENDER = "poms_auto_submit <noreply@fnal.gov>"
RUNS_IN_LOG_TAIL = 2
RUN_START = re.compile(r"===== \w+ run start =====")
POMS_URL = "https://pomsgpvm02.fnal.gov/poms"
POMS_SUBMISSION_URL = POMS_URL + "/submission_details?submission_id={submission_id}"
POMS_STAGE_URL = POMS_URL + "/campaign_stage_info/{experiment}/{role}?campaign_stage_id={campaign_stage_id}"


# Every handled failure of a run: its exit code, how many runs in a row it must
# fail before it is mailed (None: a one-off event, mailed every time) and the
# subject's title. Codes below 20 are notified at once; 20 and up are expected
# to clear on their own and mail only after a streak (ADR-0025).
Mode = collections.namedtuple("Mode", "code threshold title")
MODES = {
    "crash": Mode(1, 1, "unexpected error"),
    "output_definitions": Mode(10, 1, "output definitions cannot be inferred"),
    "recovery_failed": Mode(11, 1, "recovery failed"),
    "cleanup_failed": Mode(12, 1, "cleanup failed"),
    "unconfirmed_launch": Mode(13, None, "launch not confirmed"),
    "launch_failed": Mode(14, 1, "POMS launch failed"),
    "migration_failed": Mode(15, 1, "SBN migration failed"),
    # input-dataset-per-slice: the stage must have no split type (ADR-0100).
    "split_type_set": Mode(16, 1, "stage has a split type"),
    "poms_unavailable": Mode(20, 3, "POMS unavailable"),
    "sam_error": Mode(21, 1, "SAM error"),
    "straggler_failed": Mode(22, 3, "trailing job removal failed"),
    # Expected for a while (files only on scratch until moved), so a day of hourly runs.
    "migration_held": Mode(23, 24, "SBN migration waiting"),
    # A Submission with no job progress for 6 runs when no recovery follows; mailed once per Submission (ADR-0039).
    "stalled_jobs": Mode(24, None, "no job progress"),
}


def describe(exc, limit=80):
    """`ExcType: first line of the message`, cut to `limit` characters."""
    first = (str(exc).strip().splitlines() or [""])[0]
    text = f"{type(exc).__name__}: {first}".rstrip(": ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def log_tail(log_file):
    """The log lines from the second-to-last run start marker (the previous
    run, then this one), or the whole log when it holds fewer."""
    try:
        with open(log_file) as fh:
            lines = fh.read().splitlines()
    except OSError as e:
        return [f"(could not read {log_file}: {e})"]
    starts = [i for i, line in enumerate(lines) if RUN_START.search(line)]
    return lines[starts[-RUNS_IN_LOG_TAIL]:] if len(starts) >= RUNS_IN_LOG_TAIL else lines


class Alerter(logging.Handler):
    """Settings are read once: the ini's `[email] to` (missing section, key or
    value means no recipient) and from `cfg` the campaign_name, experiment,
    role, log_file and state_file."""

    def __init__(self, parser, cfg):
        super().__init__()
        self._cfg = cfg
        self.to = parser.get("email", "to", fallback="").strip()
        self.campaign_name = cfg["campaign_name"]
        self.experiment = cfg["experiment"]
        self.role = cfg["role"]
        self.log_file = cfg["log_file"]
        self.dry_run = False
        self.campaign_stage_id = None
        self.failures = {}

    def activate(self, dry_run=False):
        """Listen to the root logger's alert events; call after logging is set up
        so the log file already holds the record that raised the alert. Events
        are INFO or WARNING records, so the root logger must be at INFO or lower."""
        self.dry_run = dry_run
        root = logging.getLogger()
        if self not in root.handlers:
            root.addHandler(self)

    def reset(self):
        """Forget this run's failures (a process is one run; tests simulate several)."""
        self.failures = {}

    def emit(self, record):
        stage_id = getattr(record, "campaign_stage_id", None)
        if stage_id is not None:
            self.campaign_stage_id = stage_id
        subject = getattr(record, "alert", None)
        if subject:
            self.report(subject, getattr(record, "submission_id", None))
        mode = getattr(record, "failure", None)
        if mode:
            detail = getattr(record, "detail", None)
            if detail is None and record.exc_info and record.exc_info[1]:
                detail = describe(record.exc_info[1])
            self.note(mode, detail=detail, submission_id=getattr(record, "submission_id", None))

    def note(self, mode, subject=None, detail=None, submission_id=None):
        """Record that `mode` failed this run. An unknown mode counts as a crash.
        A one-off event is mailed now; the others when `finish()` applies their streak."""
        if mode not in MODES:
            mode, detail = "crash", f"unknown failure mode {mode!r}"
        title = MODES[mode].title
        subject = subject or (f"{title}: {detail}" if detail else title)
        self.failures.setdefault(mode, (subject, submission_id))
        if MODES[mode].threshold is None:
            self.report(subject, submission_id)

    @contextlib.contextmanager
    def guard(self, name):
        """Record an exception raised in the block as a crash `<name> failed: ...`; re-raises."""
        try:
            yield
        except Exception as e:
            self.note("crash", subject=f"{name} failed: {describe(e)}")
            raise

    def finish(self):
        """End of a run: mail the failed modes whose streak has reached their
        threshold, update the streaks, and return the exit code (0 when
        nothing failed). A dry run mails and records nothing."""
        streaks = state.read(self._cfg, "failure_streaks", {}) or {}
        current = {}
        for mode, (subject, submission_id) in self.failures.items():
            threshold = MODES[mode].threshold
            if threshold is None:
                continue
            current[mode] = streaks.get(mode, 0) + 1
            if current[mode] == threshold:
                self.report(subject, submission_id)
        if not self.dry_run:
            state.write(self._cfg, "failure_streaks", current)
        return min((MODES[mode].code for mode in self.failures), default=0)

    def report(self, subject, submission_id=None):
        """Mail `subject` plus the log tail. False, never an exception, when
        nothing is sent."""
        if not self.to or self.dry_run:
            return False
        msg = EmailMessage()
        msg["From"], msg["To"] = SENDER, self.to
        msg["Subject"] = f"[poms_auto_submit] {self.campaign_name}: {subject}"
        lines = [f"Campaign: {self.campaign_name}", *self._poms_link(submission_id)]
        lines += ["", "Log (previous run and this one):", *log_tail(self.log_file)]
        msg.set_content("\n".join(lines) + "\n")
        try:
            smtp = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=SMTP_TIMEOUT_SECONDS)
            try:
                smtp.send_message(msg)
            finally:
                smtp.quit()
        except Exception as e:
            logging.warning("could not send alert mail: %s", e)
            return False
        return True

    def _poms_link(self, submission_id):
        if submission_id is not None:
            return [f"Submission: {submission_id}", f"POMS: {POMS_SUBMISSION_URL.format(submission_id=submission_id)}"]
        if self.campaign_stage_id:
            return [f"POMS: {POMS_STAGE_URL.format(experiment=self.experiment, role=self.role, campaign_stage_id=self.campaign_stage_id)}"]
        return []
