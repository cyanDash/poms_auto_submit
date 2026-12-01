#!/bin/bash
# Mirrors one Output Definition from SBND SAM to SBN SAM: checks before and after
# with a few queries per 200 files instead of three samweb calls per file, and
# runs the same mirror scripts (next to it, in SBND2026A_scripts). Replaces
# sbnd_to_sbn_mirror/migrate_definition.sh:
# it prints the same lines migration.py reads from the log ("File not mirrored",
# "sbn.migrate field error", "Done Mirroring Dataset!!!!"). See docs/adr/0034.
# Usage: bash migrate_definition.sh <definition>

set -euo pipefail

definition="$1"
mirror="${MIRROR_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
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
already=$(names_in sbn < "${definition}.list")
if [ -n "$already" ]; then
    echo "$already" | report "File already exists in SBN -> "
    exit 1
fi
echo "Done checking DB before mirroring"

echo "Checking sbn.migrate before mirroring"
flagged=$(samweb -e sbnd list-files "defname: ${definition} and sbn.migrate 0,1,2")
if [ -n "$flagged" ]; then
    echo "$flagged" | report "sbn.migrate is not null for file -> "
    exit 1
fi
echo "Done checking sbn.migrate before mirroring"

echo "Migrate_sam_files"
python "${mirror}/SBND2026A_scripts/migrate_sam_files_drop_parents.py" --def "$definition"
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
python "${mirror}/SBND2026A_scripts/migrate_sam_definitions.py" -d "$definition"
echo "Done"

echo "Done Mirroring Dataset!!!!"

echo "SBND:"
samweb -e sbnd list-definition-files "$definition" --summary

echo "SBN:"
samweb -e sbn list-definition-files "$definition" --summary
