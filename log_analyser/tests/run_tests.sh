#!/bin/bash
# Offline tests through the single interface, using saved fixtures as the two adapters.
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd); R=$here/..; fail=0
chk() { if [[ "$2" == "$3" ]]; then echo "ok   $1"; else echo "FAIL $1: got '$2' want '$3'"; fail=1; fi; }
t=$(mktemp -d); mkdir -p "$t/logs"
cp "$here/fixtures/87583584_history.tsv" "$t/"
# without logs: all late failures listed as needing logs
o=$("$R/failed_workers.sh" --out "$t" 87583584@jobsub01.fnal.gov)
chk "44 failed counted" "$(grep -c '^44 of' <<<"$o")" 1
chk "needs logs shown"  "$(grep -c 'needs logs' <<<"$o")" 1
# with two saved logs placed in the cache (no --logs: reads what is cached)
cp "$here"/fixtures/logs/87589171.0.* "$here"/fixtures/logs/87589172.0.* "$t/logs/" 2>/dev/null
o=$("$R/failed_workers.sh" --out "$t" 87583584@jobsub01.fnal.gov)
chk "cached log read" "$(grep -c 'LogicError' <<<"$o")" 1
chk "event count parsed" "$(grep -c 'events 0' "$t/failed.tsv")" 2
chk "one worker filter" "$("$R/failed_workers.sh" --out "$t" --worker 87589171.0 87583584@jobsub01.fnal.gov | head -1 | cut -c1-2)" "1 "
# no-log + held + early_death rows, condor reason kept (fixture 55)
t2=$(mktemp -d); mkdir "$t2/logs"; cp "$here/fixtures/held/55_history.tsv" "$t2/"
o=$("$R/failed_workers.sh" --logs --out "$t2" 55@jobsub01.fnal.gov 2>/dev/null)
chk "3 of 4 failed" "$(grep -c '^3 of 4' <<<"$o")" 1
chk "run-time condor reason kept" "$(grep -c 'Run Time/limit' <<<"$o")" 1
chk "held reason shown" "$(grep -c 'Policy hold: memory' <<<"$o")" 1
chk "early death shown" "$(grep -c 'before any log' <<<"$o")" 1
exit $fail
