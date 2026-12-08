# Run the mirror on the host, not in an SL7 container

## Context

`run_migration_container.sh` started an apptainer SL7 container and sourced
`~/setup_SBND2026A.sh`, which sets up sbndcode v10_14_02_03 from sbndpro's
`mcp/SBND2026A/localProducts_...` area (outside this repo) with `mrbsetenv`. The
mirror needs none of it: `python3` with `requests`, the samweb client and
`samweb`, and coreutils. Inside that container `python` was 2.7.5 and `python3`
3.6.8, so which interpreter ran depended on the setup script.

## Decision

`MIRROR_SCRIPTS/run_migration.sh` sources `MIRROR_SCRIPTS/env.sh` and runs
`migrate_definition.sh` on the GPVM itself. `env.sh` puts the `sam_web_client`
v3_6 product on cvmfs (`bin/` on PATH, `python/` on PYTHONPATH; it bundles
`six`), points `BEARER_TOKEN_FILE` at the production token and sets
`SAM_EXPERIMENT=sbnd`. The scripts call `python3` (the host's 3.9).
`samweb-client` is not on PyPI, so it cannot go in requirements.txt; the pinned
cvmfs product is its equivalent. `run_migration_container.sh` is removed.

Tested with `env -i` and only that PATH/PYTHONPATH: the mirror script and
`samweb` ran, and a whole definition mirrored through `run_migration.sh`.

## Consequences

- No dependency on sbndcode, its localProducts or any file outside the repo and cvmfs.
- Changing the client version means changing `SAM_WEB_CLIENT_DIR` in `env.sh`.
- The migration cron probe no longer checks apptainer or `setup_SBND2026A.sh`.
