#!/bin/bash
# Read one fife_wrap log pair on disk. No network, no UPS.
#   read_log.sh <out> [err]           full human report (sections)
#   read_log.sh --brief <out> [err]   one TSV line: exit  events  vmhwm_mb  signature

grep_tag() {
  local label="$1" file="$2"; shift 2
  [[ -n "$file" && -f "$file" ]] || return 0
  grep -n "$@" "$file" 2>/dev/null | sed -E "s/^([0-9]+)/${label}:\1/"
}
dedupe() { awk '!seen[$0]++'; }

analyze_one() {
  local outfile="$1" errfile="${2:-}"
  [[ -n "$errfile" && -f "$errfile" ]] || errfile=""

  echo
  echo "== $(basename "$outfile") =="
  echo "out: $outfile"
  echo "err: ${errfile:-<none found>}"

  echo
  echo "-- Final status --"
  local block
  block=$( { grep_tag out "$outfile" -E "COMPLETED with exit status|trying to exit"
             grep_tag err "$errfile" -E "COMPLETED with exit status|trying to exit"
           } | dedupe ) || true
  echo "${block:-(not found)}"

  echo
  echo "-- fife_wrap-level failure signatures --"
  block=$( { grep_tag out "$outfile" -E "command not found|No such file or directory|^Running: None|Entering file loop|leaving file loop"
             grep_tag err "$errfile" -E "command not found|No such file or directory|^Running: None|Entering file loop|leaving file loop"
           } | dedupe ) || true
  echo "${block:-(none found)}"

  echo
  echo "-- art/LArSoft exceptions (out + err) --"
  block=$(grep_tag out "$outfile" -E "%MSG-s|ArtException|ProductNotFound|EventProcessorFailure|FatalRootError" -A 4 | dedupe) || true
  echo "${block:-(none found in out)}"

  local exit_line exit_code
  exit_line=$(grep -n "Art has completed and will exit with status" "$outfile" | tail -1 || true)
  exit_code=""
  if [[ -n "$exit_line" ]]; then
    local exit_lineno=${exit_line%%:*}
    exit_code=$(grep -oE "status [0-9]+" <<< "$exit_line" | grep -oE "[0-9]+")

    if [[ -n "$exit_code" && "$exit_code" != "0" ]]; then
      local art_lineno exc_block
      art_lineno=$(grep -n "%MSG-s ArtException:" "$outfile" | awk -F: -v e="$exit_lineno" '$1<e {l=$1} END{print l}') || true
      exc_block=""
      if [[ -n "$art_lineno" ]]; then
        exc_block=$(awk -v s="$art_lineno" -v e="$exit_lineno" 'NR>=s && NR<=e {print "out:" NR ":" $0}' "$outfile")
      fi
      if [[ -n "$errfile" ]]; then
        local last_lar_lineno err_lines
        last_lar_lineno=$(grep -n "^Running: lar -c" "$errfile" | tail -1 | cut -d: -f1) || true
        if [[ -n "$last_lar_lineno" ]]; then
          err_lines=$(grep -inE "error|exception|traceback|not found|failed|abort|segmentation" "$errfile" \
            | awk -F: -v start="$last_lar_lineno" '$1+0 >= start' \
            | grep -viE "cvmfs info repo|switched to catalog|ifdh: config|ifdh constructor|^[0-9]+:inhaled environment:" \
            | sed -E "s/^([0-9]+)/err:\1/") || true
          exc_block+=$'\n'"$err_lines"
        fi
      fi
      exc_block=$(dedupe <<< "$exc_block" | sed '/^$/d')
      if [[ -n "$exc_block" ]]; then
        echo
        echo "-- Full ArtException + corresponding stderr leading up to nonzero exit (status ${exit_code}) --"
        echo "$exc_block"
      fi
    fi
  fi

  echo
  echo "-- SAM consumer / retry signatures --"
  case "$(basename "$outfile")" in
    *.v[0-9]*.out) echo "NOTE: $(basename "$outfile") is a RETRY attempt of this node (condor restarted it);"
                   echo "      the un-suffixed log is the earlier attempt -- read both." ;;
  esac
  block=$( { grep_tag out "$outfile" -E "executable was killed|is in state bad|cannot restart it|Got consumerid of: *$|should follow immediately after the equal sign"
             grep_tag err "$errfile" -E "executable was killed|is in state bad|cannot restart it|Got consumerid of: *$|should follow immediately after the equal sign"
             grep_tag err "$errfile" -oE "sam-process-id= " 
           } | dedupe ) || true
  echo "${block:-(none found)}"
  if grep -qE "is in state bad|Got consumerid of: *$" "$outfile" "$errfile" 2>/dev/null; then
    echo "=> retry died at SAM consumer setup: an earlier attempt's SAM process went 'bad' (usually"
    echo "   killed -- check condor LastHoldReason, e.g. Docker memory limit). Real cause is the FIRST attempt."
  fi

  echo
  echo "-- Per-stage event summary --"
  block=$(grep_tag out "$outfile" -E "TrigReport Events total" | dedupe) || true
  echo "${block:-(none found)}"

  echo
  echo "-- Per-stage memory consumption --"
  block=$(grep_tag out "$outfile" -E "MemReport  VmPeak" | dedupe) || true
  echo "${block:-(none found)}"

  echo
  echo "-- Disk usage (output dir size) --"
  local du_line
  du_line=$(awk '/Here is the contents of the dir BEFORE renaming/{f=1; next} f && NF>0 {print; exit}' "$outfile") || true
  echo "${du_line:-(not found)}"

  echo
  echo "-- Metadata postscript (declare/copy-back to SAM/pnfs) --"
  if grep -q "Validating metadata" "$outfile"; then
    local n_invalid
    n_invalid=$(grep -cE "Metadata is invalid|Invalid JSON data" "$outfile" || true)
    if [[ "${n_invalid:-0}" -gt 0 ]]; then
      echo "METADATA VALIDATION FAILED (${n_invalid} hits) -- declare-file/ifdh cp SKIPPED for those outputs. Unique reasons:"
      grep -A6 -E "Metadata is invalid|Invalid JSON data" "$outfile" | grep -v "^--$" | sed '/^$/d' | sort -u
      echo
      echo "-- Example metadata JSON (first output file, for inspecting the reported error) --"
      local json_marker_lines
      mapfile -t json_marker_lines < <(grep -n "Here is the .* json\.\.\." "$outfile" | head -2 | cut -d: -f1)
      if [[ ${#json_marker_lines[@]} -eq 2 ]]; then
        awk -v s="${json_marker_lines[0]}" -v e="${json_marker_lines[1]}" 'NR>s && NR<e' "$outfile"
      else
        echo "(couldn't find two 'Here is the ... json...' markers to bound the block)"
      fi
    else
      echo "Metadata validated OK."
    fi

    echo
    block=$(grep_tag out "$outfile" -E "COPIED .* file|COPYING .* file|Dataset definition .* has been created with id") || true
    block=$(dedupe <<< "$block" | sed '/^$/d')
    if [[ -z "$block" ]]; then
      echo "-- No copy-back/declare-file/create-definition messages found --"
      echo "No output was actually declared or copied back, even though fife_wrap may still exit 0."
      if [[ -n "$errfile" ]]; then
        local postscript_lineno err_lines
        postscript_lineno=$(grep -n "leaving file loop:" "$errfile" | tail -1 | cut -d: -f1) || true
        if [[ -n "$postscript_lineno" ]]; then
          err_lines=$(grep -inE "error|exception|traceback|not found|failed|abort|segmentation" "$errfile" \
            | awk -F: -v start="$postscript_lineno" '$1+0 >= start' \
            | grep -viE "cvmfs info repo|switched to catalog|ifdh: config|ifdh constructor| -- error text:|^[0-9]+:inhaled environment:" \
            | sed -E "s/^([0-9]+)/err:\1/") || true
          block=$(dedupe <<< "$err_lines" | sed '/^$/d')
        fi
      fi
      echo "${block}"
    else
      local defs other
      defs=$(grep -E "Dataset definition .* has been created with id" <<< "$block") || true
      if [[ -n "$defs" ]]; then
        printf '%-10s %-75s %s\n' "TIER" "DEFINITION NAME" "ID"
        while IFS= read -r line; do
          local content name id tier
          content=${line#out:*:}
          name=$(sed -E "s/^Dataset definition '([^']+)'.*/\1/" <<< "$content")
          id=$(sed -E "s/.*created with id ([0-9]+).*/\1/" <<< "$content")
          tier=$(sed -E "s/^.*_([A-Za-z0-9]+)_sbnd$/\1/" <<< "$name")
          printf '%-10s %-75s %s\n' "$tier" "$name" "$id"
        done <<< "$defs"
      fi
      other=$(grep -vE "Dataset definition .* has been created with id" <<< "$block") || true
      if [[ -n "$other" ]]; then
        [[ -n "$defs" ]] && echo
        echo "$other"
      fi
    fi
  else
    echo "(no 'Validating metadata' line in .out -- postscript didn't run, or this cfg has no metadata postscript stage)"
  fi
}

brief_one() {
  local o=$1 e=$2 ec ev mem sg
  ec=$(grep -a "COMPLETED with exit status" "$o" | tail -1); ec=${ec##*exit status }; ec=${ec:-NONE}
  ev=$(grep -a "TrigReport Events total" "$o" | tail -1 | grep -oE "total = [0-9]+" | grep -oE "[0-9]+")
  mem=$(grep -aoE "VmHWM *= *[0-9.]+" "$o" | tail -1 | grep -oE "[0-9.]+$")
  sg=$(grep -ahE -m1 -A2 "LogicError|ProductNotFound|FatalRootError|bad_alloc|Segmentation|cannot get next file|executable was killed|command not found|No such file" "$o" ${e:+"$e"} 2>/dev/null | head -3)
  if [[ $(head -1 <<<"$sg") == *BEGIN ]]; then sg=$(sed -n '2,3p' <<<"$sg" | sed 's/^ *//' | paste -sd' '); else sg=$(head -1 <<<"$sg"); fi
  sg=$(cut -c1-220 <<<"$sg")
  printf '%s\t%s\t%s\t%s\n' "$ec" "${ev:--}" "${mem:--}" "${sg:-no known signature}"
}
brief=0; [[ ${1:-} == --brief ]] && { brief=1; shift; }
out=${1:?usage: read_log.sh [--brief] <out> [err]}; err=${2:-${out%.out}.err}
[[ -f $out ]] || { echo "out file not found: $out" >&2; exit 1; }
[[ -f $err ]] || err=""
if [[ $brief -eq 1 ]]; then brief_one "$out" "$err"; else analyze_one "$out" "$err"; fi
