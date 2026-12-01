"""Mail the operator when a run goes wrong (docs/adr/0025).

One `Alerter` per config, built by `load_config` as `cfg["alert"]`. A script
calls `activate(dry_run)` once its logging is set up, wraps its run in
`guard(name)`, and calls `report(subject)` for a failure that is not an
exception. Modules that must not import this one (PomsSession) log with
`extra=` instead:

    extra={"alert": "<subject>", "submission_id": <id or omitted>}   mail now
    extra={"campaign_stage_id": <id>}                                 remember for the POMS link

A dry run, or no `[email] to`, means no mail and no error.
"""

import contextlib
import logging
import re
import smtplib
from email.message import EmailMessage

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
    role and log_file."""

    def __init__(self, parser, cfg):
        super().__init__()
        self.to = parser.get("email", "to", fallback="").strip()
        self.campaign_name = cfg["campaign_name"]
        self.experiment = cfg["experiment"]
        self.role = cfg["role"]
        self.log_file = cfg["log_file"]
        self.dry_run = False
        self.campaign_stage_id = None

    def activate(self, dry_run=False):
        """Listen to the root logger's alert events; call after logging is set up
        so the log file already holds the record that raised the alert. Events
        are INFO or WARNING records, so the root logger must be at INFO or lower."""
        self.dry_run = dry_run
        root = logging.getLogger()
        if self not in root.handlers:
            root.addHandler(self)

    def emit(self, record):
        stage_id = getattr(record, "campaign_stage_id", None)
        if stage_id is not None:
            self.campaign_stage_id = stage_id
        subject = getattr(record, "alert", None)
        if subject:
            self.report(subject, getattr(record, "submission_id", None))

    @contextlib.contextmanager
    def guard(self, name):
        """Mail `<name> failed: <exception>` when the block raises; re-raises."""
        try:
            yield
        except Exception as e:
            self.report(f"{name} failed: {describe(e)}")
            raise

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
