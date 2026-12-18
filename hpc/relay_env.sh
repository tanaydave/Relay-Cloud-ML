# Source this file (do not run it) from the repo root, at the top level of a Relay HPC script.
#
# 1. Loads config/relay.env and EXPORTS every setting, so the Python autoscaler, router and replay
#    see them. (A plain `source config/relay.env` does not export, so Python fell back to its own
#    defaults, for example MAX_REPLICAS=3.)
# 2. Settings in RELAY_OVERRIDABLE that are already in the environment win over relay.env, so one run
#    or study can change them on the command line:  MAX_REPLICAS=10 bash hpc/run_study.sh hour
# 3. Defines relay_router_for (which router a strategy uses) and relay_run_dir (a run's results folder),
#    so control.sbatch and run_study.sh always agree.
#
# Strategies: a, b, c and c1 use the round robin router (as in the original runs; c1 = c);
#             c2 is Strategy C with the central queue router (hpc/router_jsq.py --policy score).

RELAY_OVERRIDABLE=(
  MAX_REPLICAS MIN_REPLICAS CHECK_INTERVAL_S SCALE_DOWN_WINDOW_S
  CPU_TARGET_PERCENT QUEUE_THRESHOLD TAP_SATURATION_THRESHOLD TAP_EWMA_ALPHA
  COLD_START_S ROUTER_POLICY ROUTER_CANCEL_ON_DISCONNECT MAX_MODEL_LEN RESULTS_STUDY CHAIN PATTERNS
  C2_SLOTS C2_W_QUEUE C2_W_KV C2_NEW_BONUS C2_NEW_WINDOW_S C2_HOLD C2_QUEUE_TIMEOUT_S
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
export ROUTER_POLICY="${ROUTER_POLICY:-rr}"
export ROUTER_CANCEL_ON_DISCONNECT="${ROUTER_CANCEL_ON_DISCONNECT:-1}"
export COLD_START_S="${COLD_START_S:-60}"
export MAX_REPLICAS="${MAX_REPLICAS:-3}"
export MAX_MODEL_LEN="${MAX_MODEL_LEN:-8192}"
export C2_SLOTS="${C2_SLOTS:-256}" C2_W_QUEUE="${C2_W_QUEUE:-1.0}" C2_W_KV="${C2_W_KV:-1.0}"
export C2_NEW_BONUS="${C2_NEW_BONUS:-0.3}" C2_NEW_WINDOW_S="${C2_NEW_WINDOW_S:-120}" C2_HOLD="${C2_HOLD:-1}"
export C2_QUEUE_TIMEOUT_S="${C2_QUEUE_TIMEOUT_S:-110}"

# relay_router_for <strategy>: the routing a strategy runs with. c1 is always round robin and c2 always the
# central queue; a, b and c use ROUTER_POLICY (rr unless set).
relay_router_for() {
  case "$1" in
    c1) echo rr ;;
    c2) echo score ;;
    *) echo "$ROUTER_POLICY" ;;
  esac
}

# relay_control_time / relay_replica_time <pattern>: Slurm time limits for runs longer than the #SBATCH defaults
# (control 02:30:00, replica 02:00:00). Empty for 720 s and 1 hour runs, so those submit exactly as before.
# A 2 hour run needs the first replica alive for the whole replay, and the control job also waits up to 40 min for it.
relay_control_time() { case "$1" in *_2h) echo "03:30:00" ;; esac; }
relay_replica_time() { case "$1" in *_2h) echo "03:00:00" ;; esac; }

# relay_run_dir <study> <strategy> <pattern> <repeat> [threshold]
# Prints results/hpc/<study>/<strategy letter>_<pattern>_r<repeat>[_<variant>].
# The variant joins, in order: c1 or c2, t<threshold>, and the routing if a, b or c do not use round robin.
# RESULTS_STUDY, if set, replaces <study>.
relay_variant() {
  local strategy="$1" threshold="${2:-}" parts=()
  case "$strategy" in c1|c2) parts+=("$strategy") ;; esac
  if [ -n "$threshold" ]; then parts+=("t${threshold}"); fi
  case "$strategy" in c1|c2) ;; *) if [ "$ROUTER_POLICY" != "rr" ]; then parts+=("$ROUTER_POLICY"); fi ;; esac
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
