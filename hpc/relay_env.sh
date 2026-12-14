# Source this file (do not run it) from the repo root, at the top level of a Relay HPC script.
#
# 1. Loads config/relay.env and EXPORTS every setting, so the Python autoscaler, router and replay
#    see them. (A plain `source config/relay.env` does not export, so Python fell back to its own
#    defaults, for example MAX_REPLICAS=3.)
# 2. Settings in RELAY_OVERRIDABLE that are already in the environment win over relay.env, so one run
#    or study can change them on the command line:  MAX_REPLICAS=3 ROUTER_POLICY=rr bash hpc/run_study.sh ...
# 3. Defines relay_run_dir, the one place that names a run's results folder.

RELAY_OVERRIDABLE=(
  MAX_REPLICAS MIN_REPLICAS CHECK_INTERVAL_S SCALE_DOWN_WINDOW_S
  CPU_TARGET_PERCENT QUEUE_THRESHOLD TAP_SATURATION_THRESHOLD TAP_EWMA_ALPHA
  COLD_START_S C1_COLD_START_S C2_COLD_START_S
  ROUTER_POLICY ROUTER_CANCEL_ON_DISCONNECT MAX_MODEL_LEN RESULTS_STUDY
)

_relay_restore=""
for _relay_k in "${RELAY_OVERRIDABLE[@]}"; do
  eval "_relay_set=\${${_relay_k}+x}"
  if [ -n "$_relay_set" ]; then
    _relay_restore+="export ${_relay_k}=$(printf '%q' "${!_relay_k}");"
  fi
done
set -a
# shellcheck disable=SC1091
source config/relay.env
set +a
eval "$_relay_restore"
unset _relay_k _relay_set _relay_restore

# Defaults for settings an older config/relay.env may not have.
export ROUTER_POLICY="${ROUTER_POLICY:-jsq}"
export ROUTER_CANCEL_ON_DISCONNECT="${ROUTER_CANCEL_ON_DISCONNECT:-1}"
export C1_COLD_START_S="${C1_COLD_START_S:-60}"
export C2_COLD_START_S="${C2_COLD_START_S:-300}"
export MAX_MODEL_LEN="${MAX_MODEL_LEN:-8192}"

# relay_run_dir <study> <strategy> <pattern> <repeat> [threshold]
# Prints results/hpc/<study>/<strategy letter>_<pattern>_r<repeat>[_<variant>].
# The variant joins, in order: c1 or c2, t<threshold>, jsq. RESULTS_STUDY, if set, replaces <study>.
relay_variant() {
  local strategy="$1" threshold="${2:-}" parts=()
  case "$strategy" in c1|c2) parts+=("$strategy") ;; esac
  if [ -n "$threshold" ]; then parts+=("t${threshold}"); fi
  if [ "$ROUTER_POLICY" = "jsq" ]; then parts+=("jsq"); fi
  local IFS=_
  echo "${parts[*]+"${parts[*]}"}"
}

relay_run_dir() {
  local study="${RESULTS_STUDY:-$1}" strategy="$2" pattern="$3" repeat="$4" threshold="${5:-}"
  local letter="${strategy:0:1}" variant
  variant="$(relay_variant "$strategy" "$threshold")"
  local dir="results/hpc/${study}/${letter}_${pattern}_r${repeat}"
  if [ -n "$variant" ]; then dir="${dir}_${variant}"; fi
  echo "$dir"
}
