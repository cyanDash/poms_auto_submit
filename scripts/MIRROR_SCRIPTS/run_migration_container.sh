#!/bin/bash
# Copied from sbnd_to_sbn_mirror on 2026-12-01 (see README.md here). Changed: it runs
# the scripts next to itself, and from the log's directory, not from the mirror directory.
# Non-interactive equivalent of:
#   start_SL7dev_jsl.sh -> source setup_SBND2026A.sh -> cd sbnd_to_sbn_mirror
#   -> source ./migrate_definition.sh <def> 2>&1 | tee <log>
# Usage (inside a screen): bash run_migration_container.sh <definition> <log_file>
def="$1"; log="$2"
scripts="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
work="$(dirname "$log")"   # where migrate_definition.sh writes <definition>.list
export BEARER_TOKEN_FILE=/tmp/bt_u$(id -u)_production

/cvmfs/oasis.opensciencegrid.org/mis/apptainer/current/bin/apptainer exec \
  --pid --ipc \
  -B /etc/hosts,/tmp,/opt,/cvmfs,/exp/,/pnfs/,/nashome \
  -B /etc/profile.d/jobsub_lite.sh,/etc/condor/,/etc/grid-security/ \
  --home ~/:${HOME} --pwd ${work} \
  /cvmfs/singularity.opensciencegrid.org/fermilab/fnal-dev-sl7:jsl \
  /bin/bash -c "source /etc/profile.d/jobsub_lite.sh; source ${HOME}/setup_SBND2026A.sh; cd ${work}; \
    echo \"Start \$(date) on \$(hostname -s): ${def}\"; \
    bash ${scripts}/migrate_definition.sh '${def}' 2>&1 | tee '${log}'; \
    echo \"Finished \$(date) exit=\${PIPESTATUS[0]}\" | tee -a '${log}'"
