# Group the scripts by role

## Context

`scripts/` held 20 files flat: the cron entry point, the POMS and SAM layers, the
state and alert plumbing, and the recovery, cleanup and migration stages, with
their shell scripts beside them.

## Decision

```
scripts/
  poms_auto_submit.py          the cron entry point (path unchanged)
  show_output_definitions.py   operator tool
  _paths.py                    puts every folder below on sys.path
  core/      state.py, alert.py
  poms/      poms_session.py, poms_raw_client.py, poms_client_bootstrap.py
  jobs/      campaign_snapshot.py, condor_progress.py, condor_rm.py, stragglers.py
  sam/       sam_client.py, output_definitions.py
  recovery/  recovery.py, run_recovery.sh
  cleanup/   cleanup.py, duplicate_cleanup.py
  migration/ migration.py, run_migration_job.sh, migration_cron_probe.sh, MIRROR_SCRIPTS/  (branch sbn-migration)
```

Files were moved with `git mv`. Modules still import each other by plain name
(`import state`): `_paths.py` appends every folder under `scripts/` to
`sys.path`, and the entry points, `duplicate_cleanup.py` (run by hand) and
`test/conftest.py` import it first. A folder named like a module it holds
(`cleanup/cleanup.py`) is safe: Python skips the folder as a namespace package
once the module is found on the path. Module names must stay unique across
folders.

## Consequences

- The crontab line, `setup.sh` and `README` commands are unchanged.
- Old ADRs name the old paths; they are left as written.
- Scripts outside this repo that put `scripts/` on `sys.path` (the
  `sbnd-poms` skill) must `import _paths` after doing so.
- Packages with real imports (`from sam import output_definitions`) were
  left for later: they would rewrite every import and every `monkeypatch`
  target string in the tests.
