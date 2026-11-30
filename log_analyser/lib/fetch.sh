#!/bin/bash
# Put <cluster>.<proc>.{out,err} for the given workers into <cachedir>/logs/. Cached.
#   fetch.sh <dag>@<schedd> <cachedir> <cluster.proc>...
#   fetch.sh --all <dag>@<schedd> <cachedir>     full DAG fetch, no prompt (caller already asked)
# Strategy: per-worker `jobsub_fetchlog --partial` (~0.5 MB each). If the server
# refuses it (401, analysis user not yet authorised), ASK (y/N on stdin) before
# falling back ONCE to the DAG parent id (full tarball, GBs) for all workers.
# Declining leaves $cache/.declined and fetches nothing more.
# Tokens: never minted here; jobsub_fetchlog uses the user's own. UPS setup comes first; strict mode only after (setups.sh breaks under set -eu).
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd); source "$here/confirm_fullfetch.sh"
all=0; [[ $1 == --all ]] && { all=1; shift; }
schedd=${1#*@}; dag=${1%%@*}; dag=${dag%%.*}; cache=$2; shift 2
logs="$cache/logs"; mkdir -p "$logs"
need=(); for w in "$@"; do [[ -f $logs/$w.out ]] || need+=("$w"); done
if [[ $all -eq 1 ]]; then [[ -f $cache/.parent_done ]] && exit 0; touch "$cache/.use_parent"
else [[ ${#need[@]} -eq 0 ]] && exit 0; fi
rm -f "$cache/.declined"
source /cvmfs/fermilab.opensciencegrid.org/products/common/etc/setups.sh
setup jobsub_client >/tmp/la_jobsub_setup_$$.log 2>&1 || { echo "setup jobsub_client failed, see /tmp/la_jobsub_setup_$$.log" >&2; exit 1; }
set -o pipefail
adopt() {  # move fife_wrap*cluster.C.P.{out,err} found under $1 into $logs as C.P.*
  find "$1" -name 'fife_wrap*cluster.*.out' -o -name 'fife_wrap*cluster.*.err' | while read -r f; do
    b=$(basename "$f"); mv -n "$f" "$logs/${b#*cluster.}"
  done
}
use_parent=0; [[ -f $cache/.use_parent ]] && use_parent=1
if [[ $use_parent -eq 0 ]]; then
  for w in "${need[@]}"; do
    t=$(mktemp -d "$cache/tmp.XXXX")
    if jobsub_fetchlog -G sbnd -J "$w@$schedd" --partial --unzipdir="$t" >"$t/log" 2>&1 </dev/null; then adopt "$t"; [[ -f $logs/$w.out ]] || echo "no log files in the fetch for $w" >&2
    elif grep -q 401 "$t/log"; then rm -rf "$t"; echo "partial fetch refused (401)." >&2
      if confirm "Fetch ALL logs of DAG ${dag} instead?"; then touch "$cache/.use_parent"; use_parent=1
      else touch "$cache/.declined"; echo "full fetch declined; no logs fetched." >&2; fi
      break
    else echo "fetch failed for $w:" >&2; grep -aE "^Error|trace id" "$t/log" | grep -v OTEL | sed 's/^/  /' >&2; fi
    rm -rf "$t"
  done
fi
if [[ $use_parent -eq 1 && ! -f $cache/.parent_done ]]; then
  t="$cache/parent_tmp"; mkdir -p "$t"
  echo "fetching DAG parent ${dag}.0@${schedd} (large; this can take ~25 min)" >&2
  jobsub_fetchlog -G sbnd -J "${dag}.0@${schedd}" --unzipdir="$t" >"$t/log" 2>&1 </dev/null && adopt "$t" && touch "$cache/.parent_done" && rm -rf "$t" \
    || { echo "parent fetch failed:" >&2; grep -aE "^Error|trace id" "$t/log" | grep -v OTEL | sed 's/^/  /' >&2; }
fi
exit 0
