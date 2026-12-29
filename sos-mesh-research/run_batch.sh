#!/usr/bin/env bash
# ResQNet SOS mesh: compile the custom ONE classes and run every experiment x protocol x run index in
# ONE batch mode, with resume and per-run logs. Linux/macOS (on Windows use run_batch.ps1).
#
#   sos-mesh-research/run_batch.sh [options]
#
# Options:
#   --experiments a,b   experiments from one/experiments.tsv (default: all)
#   --protocols p,q     only these protocol files (default: as listed per experiment)
#   --runs LIST         run indices (0-based), e.g. 0-2,10 (default: 0..ResQNet.nrofRuns-1)
#   --jobs N            parallel ONE processes (default 1)
#   --xmx SIZE          JVM heap per run (default 2g)
#   --compile-only      compile and stop
#   --no-compile        skip compilation
#   --force             rerun runs that already completed
#   --dry-run           print the commands, do not run
#   --list              list experiments and their run counts
#
# Environment: ONE_DIR (default sos-mesh-research/sim), OUT_ROOT (default results/paper-mesh/one),
#              JAVA (default java), JAVAC (default javac).
#
# Each run: results/paper-mesh/one/<exp>/runs/<method>/run<NNN>/ with override.txt, settings_files.txt,
# run.log, <scenario>_ResQNetReport.txt and <scenario>_MessageStatsReport.txt. A run counts as done when
# its ResQNetReport contains the row "meta,complete,1". Every run is appended to <OUT_ROOT>/batch.log.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
ONE_DIR="${ONE_DIR:-$HERE/sim}"
OUT_ROOT="${OUT_ROOT:-$REPO/results/paper-mesh/one}"
SETTINGS="$HERE/one/settings"
MANIFEST="$HERE/one/experiments.tsv"
JAVA="${JAVA:-java}"
JAVAC="${JAVAC:-javac}"
XMX="${XMX:-2g}"
FORCE="${FORCE:-0}"
DRY="${DRY:-0}"

ALL_PROTOCOLS="epidemic,flood_hop,spray_wait,prophet,maxprop,direct,gossip_v1,resqnet"
ABLATION_PROTOCOLS="resqnet,resqnet_no_priorities,resqnet_no_copy_budget,resqnet_no_gateway_score,resqnet_no_priority_buffer,resqnet_no_battery_roles,resqnet_no_adaptive_density,resqnet_no_duty_cycle,resqnet_no_acks"

CP_SEP=":"
case "$(uname -s 2>/dev/null || echo unknown)" in MINGW*|MSYS*|CYGWIN*) CP_SEP=";" ;; esac

die() { echo "run_batch: $*" >&2; exit 1; }
log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"; }

# Path as the JVM should see it (Windows Git Bash: C:/...).
native_path() {
  if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else echo "$1"; fi
}

manifest_rows() { grep -v '^[[:space:]]*#' "$MANIFEST" | awk 'NF >= 3 {print $1, $2, $3}'; }

exp_field() { # name, field (2 = files, 3 = protocols)
  manifest_rows | awk -v n="$1" -v f="$2" '$1 == n {print $f}'
}

exp_protocols() {
  local p; p="$(exp_field "$1" 3)"
  case "$p" in all) echo "$ALL_PROTOCOLS" ;; ablations) echo "$ABLATION_PROTOCOLS" ;; *) echo "$p" ;; esac
}

exp_settings_files() { # prints absolute settings files (common first) one per line
  local files; files="$(exp_field "$1" 2)"
  [ -n "$files" ] || die "unknown experiment '$1' (see $MANIFEST)"
  echo "$SETTINGS/common.txt"
  local f
  for f in ${files//,/ }; do
    [ -f "$SETTINGS/$f" ] || die "missing settings file $SETTINGS/$f"
    echo "$SETTINGS/$f"
  done
}

exp_nrof_runs() {
  local n
  n="$(exp_settings_files "$1" | while read -r f; do grep -h '^[[:space:]]*ResQNet\.nrofRuns' "$f" || true; done \
       | tail -n 1 | sed 's/.*=[[:space:]]*//; s/[[:space:]]*$//')"
  echo "${n:-1}"
}

expand_runs() { # LIST nrof -> indices
  local list="$1" n="$2" part a b i
  if [ -z "$list" ]; then seq 0 $((n - 1)); return; fi
  for part in ${list//,/ }; do
    if [[ "$part" == *-* ]]; then a="${part%-*}"; b="${part#*-}"; else a="$part"; b="$part"; fi
    for ((i = a; i <= b && i < n; i++)); do echo "$i"; done
  done
}

# ------------------------------------------------------------------------------------------- compile
compile() {
  [ -d "$ONE_DIR/src/core" ] || die "ONE not found at $ONE_DIR. Clone it first:
  git clone https://github.com/akeranen/the-one.git $ONE_DIR"
  command -v "$JAVAC" >/dev/null 2>&1 || die "javac not found (install JDK 17 or 21)"
  mkdir -p "$ONE_DIR/target"
  local cp="target${CP_SEP}lib/*"
  if [ ! -f "$ONE_DIR/target/.one_compiled" ]; then
    log "compiling ONE sources in $ONE_DIR (once)"
    (cd "$ONE_DIR" && find src -name '*.java' -not -path 'src/test/*' > target/.one_sources.txt \
      && "$JAVAC" -nowarn -encoding UTF-8 -d target -cp "lib/*" -sourcepath src @target/.one_sources.txt) \
      || die "compiling ONE failed"
    touch "$ONE_DIR/target/.one_compiled"
  fi
  log "compiling ResQNet classes"
  local srcs=()
  local f
  while IFS= read -r f; do srcs+=("$(native_path "$f")"); done < <(find "$HERE/one" -name '*.java' | sort)
  srcs+=("$(native_path "$HERE/SosMeshRouter.java")") # original v0 router, kept compilable
  (cd "$ONE_DIR" && "$JAVAC" -encoding UTF-8 -Xlint:-options -d target -cp "$cp" -sourcepath src "${srcs[@]}") \
    || die "compiling ResQNet classes failed"
  log "compile OK"
}

# ------------------------------------------------------------------------------------------- one run
run_one() { # exp protocol index
  local exp="$1" proto="$2" idx="$3"
  local pfile="$SETTINGS/protocols/$proto.txt"
  [ -f "$pfile" ] || die "missing protocol file $pfile"
  local tag; tag="$(printf 'run%03d' "$idx")"
  local dir="$OUT_ROOT/$exp/runs/$proto/$tag"
  local scen="${exp}__${proto}__${tag}"
  local report="$dir/${scen}_ResQNetReport.txt"
  if [ "$FORCE" != "1" ] && [ -f "$report" ] && grep -q '^meta,complete,1' "$report"; then
    echo "skip  $exp $proto $idx (complete)"
    return 0
  fi
  mkdir -p "$dir"
  local args=()
  local f
  while IFS= read -r f; do args+=("$(native_path "$f")"); done < <(exp_settings_files "$exp")
  args+=("$(native_path "$pfile")")
  {
    echo "## per-run override written by run_batch.sh"
    echo "Scenario.name = $scen"
    echo "Report.reportDir = $(native_path "$dir")/"
    echo "ResQNet.experiment = $exp"
  } > "$dir/override.txt"
  args+=("$(native_path "$dir/override.txt")")
  printf '%s\n' "${args[@]}" > "$dir/settings_files.txt"
  local cmd=("$JAVA" "-Xmx$XMX" -cp "target${CP_SEP}lib/*" core.DTNSim -b "$((idx + 1)):$((idx + 1))" "${args[@]}")
  if [ "$DRY" = "1" ]; then
    echo "(cd $ONE_DIR && ${cmd[*]})"
    return 0
  fi
  local t0 t1 status
  t0="$(date +%s)"
  if (cd "$ONE_DIR" && "${cmd[@]}") > "$dir/run.log" 2>&1 && grep -q '^meta,complete,1' "$report" 2>/dev/null; then
    status="ok"
  else
    status="FAIL"
  fi
  t1="$(date +%s)"
  echo "$(date '+%Y-%m-%dT%H:%M:%S') $status $exp $proto $idx $((t1 - t0))s" >> "$OUT_ROOT/batch.log"
  echo "$status $exp $proto $idx ($((t1 - t0)) s)"
  [ "$status" = "ok" ]
}

# ------------------------------------------------------------------------------------------- main
if [ "${1:-}" = "--_one" ]; then # internal: one task from xargs
  shift
  run_one "$@" || exit 0 # failures are logged; keep the pool going
  exit 0
fi

EXPERIMENTS=""; PROTOCOLS=""; RUNS=""; JOBS=1; DO_COMPILE=1; COMPILE_ONLY=0; LIST=0
while [ $# -gt 0 ]; do
  case "$1" in
    --experiments) EXPERIMENTS="$2"; shift 2 ;;
    --protocols) PROTOCOLS="$2"; shift 2 ;;
    --runs) RUNS="$2"; shift 2 ;;
    --jobs) JOBS="$2"; shift 2 ;;
    --xmx) XMX="$2"; shift 2 ;;
    --compile-only) COMPILE_ONLY=1; shift ;;
    --no-compile) DO_COMPILE=0; shift ;;
    --force) FORCE=1; shift ;;
    --dry-run) DRY=1; shift ;;
    --list) LIST=1; shift ;;
    -h|--help) sed -n '2,30p' "$0"; exit 0 ;;
    *) die "unknown option $1" ;;
  esac
done

if [ "$LIST" = "1" ]; then
  manifest_rows | while read -r name files protos; do
    echo "$name  runs/protocol=$(exp_nrof_runs "$name")  protocols=$(exp_protocols "$name")  files=$files"
  done
  exit 0
fi

[ "$DO_COMPILE" = "1" ] && [ "$DRY" != "1" ] && compile
[ "$COMPILE_ONLY" = "1" ] && exit 0
command -v "$JAVA" >/dev/null 2>&1 || die "java not found"
mkdir -p "$OUT_ROOT"

[ -n "$EXPERIMENTS" ] || EXPERIMENTS="$(manifest_rows | awk '{print $1}' | paste -sd, -)"
TASKS=()
for exp in ${EXPERIMENTS//,/ }; do
  n="$(exp_nrof_runs "$exp")"
  for proto in $(exp_protocols "$exp" | tr ',' ' '); do
    if [ -n "$PROTOCOLS" ] && [[ ",$PROTOCOLS," != *",$proto,"* ]]; then continue; fi
    for idx in $(expand_runs "$RUNS" "$n"); do TASKS+=("$exp $proto $idx"); done
  done
done
log "${#TASKS[@]} runs queued (jobs=$JOBS, out=$OUT_ROOT)"
[ "${#TASKS[@]}" -gt 0 ] || exit 0

export ONE_DIR OUT_ROOT JAVA JAVAC XMX FORCE DRY
if [ "$JOBS" -le 1 ]; then
  for t in "${TASKS[@]}"; do
    # shellcheck disable=SC2086
    run_one $t || true
  done
else
  printf '%s\n' "${TASKS[@]}" | xargs -P "$JOBS" -L 1 bash "$HERE/run_batch.sh" --_one
fi
fails="$(grep -c ' FAIL ' "$OUT_ROOT/batch.log" 2>/dev/null || true)"
log "done. batch.log: $OUT_ROOT/batch.log (FAIL lines so far: ${fails:-0})"
