#!/bin/bash
# Mirrors one Output Definition from SBND SAM to SBN SAM: checks before and after
# with a few queries per 200 files instead of three samweb calls per file, and runs
# the mirror scripts next to it (docs/adr/0034). Replaces sbnd_to_sbn_mirror/migrate_definition.sh;
# it prints the same lines migration.py reads from the log ("File not mirrored",
# "sbn.migrate field error", "Done Mirroring Dataset!!!!").
# The mirror step runs MIGRATE_PROCESSES copies of migrate_sam_files_parallel.py at once (default and
# maximum 4: the GPVMs are shared), each on its own part of the definition (docs/adr/0037).
# A rerun resumes: the mirror only takes files not yet flagged sbn.migrate 0, and the checks before
# it stop only for what a stopped job cannot have left (docs/adr/0037).
# MIGRATE_INCLUDE_SCRATCH=1 also copies scratch locations (tests only; the mirror skips them).
# Usage: bash migrate_definition.sh <definition>

set -euo pipefail

definition="$1"
mirror="${MIRROR_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
MAX_PROCESSES=4
processes="${MIGRATE_PROCESSES:-$MAX_PROCESSES}"
if ! [[ "$processes" =~ ^[0-9]+$ ]] || [ "$processes" -lt 1 ] || [ "$processes" -gt "$MAX_PROCESSES" ]; then
    echo "MIGRATE_PROCESSES=${processes} is not 1 to ${MAX_PROCESSES}; using ${MAX_PROCESSES}"
    processes="$MAX_PROCESSES"
fi
CHUNK=100       # files a mirror process declares before it flags them
LEFTOVER_MAX=$((MAX_PROCESSES * CHUNK))   # most files a stopped job leaves in SBN unflagged
BATCH=200       # file names per query
SHOWN=50        # offending files named per check; the rest are counted

# Prints the names read from stdin that `experiment`'s SAM has, BATCH names a query.
names_in() {
    local experiment="$1" name
    local batch=()
    while IFS= read -r name; do
        batch+=("$name")
        if [ "${#batch[@]}" -eq "$BATCH" ]; then
            (IFS=,; samweb -e "$experiment" list-files "file_name ${batch[*]}")
            batch=()
        fi
    done
    if [ "${#batch[@]}" -gt 0 ]; then
        (IFS=,; samweb -e "$experiment" list-files "file_name ${batch[*]}")
    fi
}

# Prints "<prefix><name>" for the first SHOWN names read from stdin, then a count.
report() {
    local prefix="$1" total=0 name
    while IFS= read -r name; do
        total=$((total + 1))
        if [ "$total" -le "$SHOWN" ]; then
            echo "${prefix}${name}"
        fi
    done
    if [ "$total" -gt "$SHOWN" ]; then
        echo "${prefix}... and $((total - SHOWN)) more (${total} in all)"
    fi
}

samweb -e sbnd list-definition-files "$definition" > "${definition}.list"

echo "Checking SBND and SBN DB before mirroring"
in_sbn=$(names_in sbn < "${definition}.list")
flagged=$(samweb -e sbnd list-files "defname: ${definition} and sbn.migrate 0")
lost=$(comm -23 <(sort <<< "$flagged") <(sort <<< "$in_sbn"))
if [ -n "$lost" ]; then
    echo "$lost" | report "File flagged migrated but not in SBN -> "
    exit 1
fi
leftover=$(comm -23 <(sort <<< "$in_sbn") <(sort <<< "$flagged"))
count=$(grep -c . <<< "$leftover" || true)
if [ "$count" -gt "$LEFTOVER_MAX" ]; then
    echo "$leftover" | report "File already exists in SBN -> "
    exit 1
fi
if [ "$count" -gt 0 ]; then
    echo "${count} file(s) already in SBN but not flagged (left by a stopped job); they will be completed"
fi
echo "Done checking DB before mirroring"

echo "Checking sbn.migrate before mirroring"
invalid=$(samweb -e sbnd list-files "defname: ${definition} and sbn.migrate 1,2")
if [ -n "$invalid" ]; then
    echo "$invalid" | report "sbn.migrate is 1 or 2 for file -> "
    exit 1
fi
echo "Done checking sbn.migrate before mirroring"

echo "Migrate_sam_files"
pids=()
for ((k = 0; k < processes; k++)); do
    (
        python3 -u "${mirror}/migrate_sam_files_parallel.py" --def "$definition" \
            --process "${k}/${processes}" --chunk "$CHUNK" ${MIGRATE_INCLUDE_SCRATCH:+--include-scratch} 2>&1 | sed -u "s/^/[p${k}] /"
        exit "${PIPESTATUS[0]}"
    ) &
    pids+=($!)
done
failed=0
for pid in "${pids[@]}"; do
    wait "$pid" || failed=1
done
if [ "$failed" -ne 0 ]; then
    echo "A mirror process failed (see the [p<k>] lines above)"
    exit 1
fi
echo "Done"

mirrored=$(names_in sbn < "${definition}.list")
missing=$(comm -23 <(sort "${definition}.list") <(sort <<< "$mirrored"))
if [ -n "$missing" ]; then
    echo "$missing" | report "File not mirrored:  -> "
fi
echo "Done checking DB after mirroring"

wrong=$(samweb -e sbnd list-files "defname: ${definition} minus sbn.migrate 0")
if [ -n "$wrong" ]; then
    echo "$wrong" | report "sbn.migrate field error:  -> "
fi
echo "Done checking sbn.migrate after mirroring"

echo "Migrate_sam_definition"
python3 "${mirror}/SBND2026A_scripts/migrate_sam_definitions.py" -d "$definition"
echo "Done"

echo "Done Mirroring Dataset!!!!"

echo "SBND:"
samweb -e sbnd list-definition-files "$definition" --summary

echo "SBN:"
samweb -e sbn list-definition-files "$definition" --summary
