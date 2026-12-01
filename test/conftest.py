import os
import sys

_repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_repo_root, "scripts"))
import _paths  # noqa: E402,F401  (every scripts/ folder on sys.path)

# poms_auto_submit tests build submissions via helpers.sub(), which never
# sets jobsub_job_id -- condor_progress.get_progress() returns no_data on a
# falsy jobsub_job_id before ever touching subprocess, so the suite stays
# offline without needing a global patch here. Tests that want a condor_q
# outcome inject get_condor_progress directly.


import logging

import pytest


@pytest.fixture(autouse=True)
def alert_isolation(monkeypatch):
    """No test sends real mail, and none leaves an Alerter on the root logger."""
    import alert
    from helpers import FakeSMTP

    FakeSMTP.sent, FakeSMTP.fail = [], False
    monkeypatch.setattr(alert.smtplib, "SMTP", FakeSMTP)
    yield
    root = logging.getLogger()
    for handler in [h for h in root.handlers if isinstance(h, alert.Alerter)]:
        root.removeHandler(handler)
