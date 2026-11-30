#!/bin/bash
# Which worker nodes of a DAG failed or were held, and why?
#   failed_workers.sh [--logs] [--worker C.P] [--out DIR] <dag>@<schedd>
# If the DAG is no longer in condor history (jobs are only logged for 30 days, but the
# DAG leaves the queue after a few days) or the partial fetch is refused, you are asked
# y/N whether to fetch ALL logs of the DAG instead; every non-failed log is then read.
# Held / early-death workers are explained from condor alone. Late failures need
# their logs: without --logs they are listed as "needs logs"; with --logs the
# logs are fetched (cached) and read. Removed workers are ignored.
# State lives in DIR (default /tmp/failed_workers/<dag>): <dag>_history.tsv,
# logs/<cluster>.<proc>.{out,err}, reports/<worker>.txt. Existing files are reused,
# so pre-placing them lets this run offline (that is how the tests work).
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd); source "$here/lib/confirm_fullfetch.sh"
me=./failed_workers.sh
usage() { cat <<U
Usage: $me [--logs | --checkall] [--worker C.P] [--out DIR] <dag>@<schedd>
  List the failed/held workers of a DAG and the cause of each.

  --logs        fetch (cached) and read logs of late failures; default is condor only
  --checkall    fetch ALL logs and read every one in full. Ideal for test submissions.
  --worker C.P  restrict to one worker, e.g. 87589171.0
  --out DIR     state dir (default /tmp/failed_workers/<dag>)
  -h, --help    this text

Requires: condor_history on PATH (pool gpcollector03), jobsub_client from cvmfs
  (UPS), and a valid token of your own for the sbnd group.

Examples:
  $me 87583584@jobsub01.fnal.gov
      One condor_history call, no download. Lists failed/held workers; held and
      early-death rows get their cause, late failures show "needs logs".

  $me --logs 87583584@jobsub01.fnal.gov
      Same, then fetches logs of the late failures (cached) and shows each cause.

  $me --checkall 87583584@jobsub01.fnal.gov

  $me --logs --worker 87589171.0 87583584@jobsub01.fnal.gov
      One worker (C.P) of the DAG; the DAG id and scheduler are still required.
U
}
logs=0; only=""; out=""; allflag=0
while [[ "${1:-}" == -* ]]; do
  case $1 in -h|--help) usage; exit 0;; --logs) logs=1; shift;; --checkall) allflag=1; shift;; --worker) only=$2; shift 2;; --out) out=$2; shift 2;;
    *) echo "bad arg $1" >&2; exit 1;; esac
done
[[ -n ${1:-} ]] || { usage >&2; exit 1; }
id=$1
dag=${id%%@*}; dag=${dag%%.*}; out=${out:-/tmp/failed_workers/$dag}
mkdir -p "$out/reports"; tsv="$out/${dag}_history.tsv"
nohist=0
if [[ $allflag -eq 1 ]]; then
  "$here/lib/fetch.sh" --all "$id" "$out"; nohist=1
elif [[ ! -s $tsv ]]; then
  "$here/lib/triage.sh" "$id" "$out" >"$out/triage.txt" 2>&1; rc=$?
  if [[ $rc -eq 2 ]]; then
    cat "$out/triage.txt" >&2
    confirm "No condor history for this DAG. Fetch ALL its logs and read them?" || exit 1
    "$here/lib/fetch.sh" --all "$id" "$out"; nohist=1
  elif [[ $rc -ne 0 ]]; then cat "$out/triage.txt" >&2; exit 1; fi
fi

# failed set: worker TAB bucket TAB exit TAB site TAB reason-from-condor
if [[ $nohist -eq 1 ]]; then  # no condor data: failed = fetched logs with nonzero exit
  rows=""; total=0
  for f in "$out"/logs/*.out; do
    [[ -f $f ]] || continue; w=$(basename "$f" .out); total=$((total+1))
    [[ -z $only || $only == "$w" ]] || continue
    if [[ $allflag -eq 1 ]]; then
      lec=$(grep -a "COMPLETED with exit status" "$f" | tail -1); lec=${lec##*exit status }
      rows+="$w"$'\tall\t'"${lec:-NONE}"$'\t-\t\n'; continue
    fi
    lec=$(tail -c 4096 "$f" | grep -a "COMPLETED with exit status" | tail -1); lec=${lec##*exit status }
    [[ $lec == 0 ]] && continue   # cheap check: last 4 KB only; no final line counts as failed
    rows+="$w"$'\tlate_fail\t'"${lec:-NONE}"$'\t-\t\n'
  done
  rows=${rows%$'\n'}; tsv="$out/logs"
else
rows=$(awk -F'\t' -v only="$only" 'NR>1 && ($1=="late_fail"||$1=="held"||$1=="early_death") && (only==""||only==$2"."$3) {
  r=($1=="held")?$12:$14; if (r==""||r=="undefined") r=($1=="held")?$14:"";
  if (r=="undefined") r="";
  if ($1=="early_death") r="died in " $7 "s, before any log"
  printf "%s.%s\t%s\t%s\t%s\t%s\n",$2,$3,$1,$4,$8,r }' "$tsv")
total=$(($(wc -l < "$tsv")-1))
fi
nf=$(grep -c . <<<"$rows")
if [[ $allflag -eq 1 ]]; then echo "checkall mode: $nf of $total logs read, exit 0 included   ($tsv)"
else echo "$nf of $total workers failed or held   ($tsv)"
fi
[[ $nf -eq 0 ]] && exit 0

if [[ $logs -eq 1 && $nohist -eq 0 ]]; then
  mapfile -t lw < <(awk -F'\t' '$2=="late_fail"{print $1}' <<<"$rows")
  [[ ${#lw[@]} -gt 0 ]] && "$here/lib/fetch.sh" "$id" "$out" "${lw[@]}"
fi

table="$out/failed.tsv"; printf 'worker\tbucket\texit\tsite\tcause\treport\n' > "$table"
while IFS=$'\t' read -r w b ec site reason; do
  cause=$reason; rep="-"
  if [[ $b == late_fail || $b == all ]]; then
    cond=${reason:+"; condor: $reason"}
    if [[ -f $out/logs/$w.out ]]; then
      IFS=$'\t' read -r lec ev mem sg < <("$here/lib/read_log.sh" --brief "$out/logs/$w.out")
      stats=""; [[ $ev != - ]] && stats=" (events $ev"; [[ $mem != - ]] && stats="${stats:- (}${stats:+, }VmHWM ${mem}MB"; [[ -n $stats ]] && stats+=")"
      cause="$sg$stats$cond"; rep="$out/reports/$w.txt"
      "$here/lib/read_log.sh" "$out/logs/$w.out" > "$rep" 2>&1
    elif [[ -f $out/.declined ]]; then cause="log not fetched (full fetch declined)$cond"
    elif [[ $logs -eq 1 ]]; then cause="no log returned by the server (job killed before output transfer?)$cond"
    else cause="needs logs (rerun with --logs)$cond"; fi
  fi
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$w" "$b" "$ec" "$site" "$cause" "$rep" >> "$table"
done <<<"$rows"

W=${COLUMNS:-$(tput cols 2>/dev/null || echo 100)}; [[ $W -gt 120 ]] && W=120; [[ $W -lt 50 ]] && W=50
echo; echo "-- causes, most common first --"
awk -F'\t' 'NR>1 { c=$5; gsub(/slot[^ ]*@[^ ]*/,"slotN@host",c); gsub(/[0-9]+ entries/,"N entries",c); gsub(/artdaq::Fragments_[^ ]+/,"artdaq::Fragments_X",c); gsub(/ \(events[^)]*\)/,"",c); gsub(/ \(VmHWM[^)]*\)/,"",c); gsub(/[0-9.]+\/[0-9.]+E\+[0-9]+/,"T/limit",c); k=$2 "\t" $3 "\t" c; n[k]++; if(!(k in e)) e[k]=$1; if(!(k in full)) full[k]=$5 }
  END { for(k in n){split(k,a,"\t"); print n[k] "\t" a[1] "\t" a[2] "\t" e[k] "\t" full[k]} }' "$table" | sort -t$'\t' -k1,1nr |
while IFS=$'\t' read -r n bk ec ex cause; do
  printf '\n%dx  %s  exit %s   e.g. %s\n' "$n" "$bk" "$ec" "$ex"
  sed 's/; condor: /\ncondor: /' <<<"$cause" | fold -s -w $((W-6)) | sed 's/^/      /'
done
echo; echo "full table: $table"
echo "per-worker reports: $out/reports/"
echo "raw logs (<cluster>.<proc>.out/.err): $out/logs/"
