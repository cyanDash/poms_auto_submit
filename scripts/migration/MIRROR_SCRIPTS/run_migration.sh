#!/bin/bash
# Runs one Output Definition's mirror on this machine, in the screen session that
# run_migration_job.sh is in, from the log's directory (the .list files land there).
# Replaces run_migration_container.sh, which ran the same in an SL7 container with
# sbndcode set up (docs/adr/0038).
# Usage: bash run_migration.sh <definition> <log_file>
def="$1"
log="$2"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${here}/env.sh"
cd "$(dirname "$log")" || exit 1

echo "Start $(date) on $(hostname -s): ${def}"
bash "${here}/migrate_definition.sh" "$def" 2>&1 | tee "$log"
echo "Finished $(date) exit=${PIPESTATUS[0]}" | tee -a "$log"
