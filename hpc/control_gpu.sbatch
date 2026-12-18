#!/bin/bash
# Control job on the CPU partition for one Relay HPC run: router, autoscaler and load generator.
#
# Usage (from the repo root):
#   sbatch hpc/control.sbatch <study> <strategy> <pattern> <repeat> [threshold]
#     strategy: a (CPU), b (queue), c or c1 (TAP-Scale, round robin router),
#               c2 (TAP-Scale with the central queue router, hpc/router_jsq.py), none
#     pattern:  sharegpt, azure_conv, azure_code (720 s), sharegpt_1h, azure_conv_1h, azure_code_1h (1 hour)
#               or steady, ramp, spike (Locust)
# Example:
#   MAX_REPLICAS=3 COLD_START_S=60 sbatch hpc/control.sbatch c2 c2 sharegpt 1
# Settings come from config/relay.env; the ones listed in hpc/relay_env.sh can be overridden as above.
# Each run has its own registry folder and replica job name, so runs of different chains can overlap.
#
#SBATCH --job-name=relay-ctrl
#SBATCH --account=csci_ga_3033_085-2026fa
#SBATCH --partition=c12m85-a100-1
#SBATCH --gres=gpu:1
#SBATCH --cpus-per-task=12
#SBATCH --mem=80GB
#SBATCH --time=02:30:00
#SBATCH --output=logs/control-%j.out

set -euo pipefail
if [ "${1:-}" = "--help" ] || [ "${1:-}" = "-h" ]; then
  sed -n '2,15p' "$0"; exit 0
fi
source hpc/relay_env.sh

# Activate venv if present
if [ -f "/scratch/${NETID}/relay_env/bin/activate" ]; then
  source "/scratch/${NETID}/relay_env/bin/activate"
fi

STUDY="${1:-main}"
STRATEGY="${2:-b}"
PATTERN="${3:-spike}"
REPEAT="${4:-1}"
THRESHOLD="${5:-}"

# c1 and c2 are Strategy C, unchanged; they differ only in routing (c1 round robin, c2 central queue).
AUTOSCALER_STRATEGY="$STRATEGY"
case "$STRATEGY" in
  c1|c2) AUTOSCALER_STRATEGY=c ;;
  a|b|c|none) ;;
  *) echo "Unknown strategy: $STRATEGY (expected a, b, c, c1, c2 or none)" >&2; exit 1 ;;
esac
export ROUTER_POLICY="$(relay_router_for "$STRATEGY")"

TIMESTAMP_START=$(date -Is)
COMMIT_HASH=$(git rev-parse HEAD 2>/dev/null || echo "unknown")
RESULTS_DIR="$(relay_run_dir "$STUDY" "$STRATEGY" "$PATTERN" "$REPEAT" "$THRESHOLD")"
VARIANT="$(relay_variant "$STRATEGY" "$THRESHOLD")"
mkdir -p "$RESULTS_DIR" logs
rm -f "${RESULTS_DIR}/FAILED"

echo "=========================================================="
echo "Starting Relay HPC Experiment Run"
echo "Study:      $STUDY"
echo "Strategy:   $STRATEGY (autoscaler strategy $AUTOSCALER_STRATEGY)"
echo "Pattern:    $PATTERN"
echo "Repeat:     $REPEAT"
echo "Results:    $RESULTS_DIR"
echo "Routing:    $ROUTER_POLICY (cancel on client disconnect: $ROUTER_CANCEL_ON_DISCONNECT)"
echo "Replicas:   ${MIN_REPLICAS} to ${MAX_REPLICAS}; scale down window ${SCALE_DOWN_WINDOW_S} s"
echo "Strategy C: horizon ${COLD_START_S} s"
echo "C2 router:  slots ${C2_SLOTS:-256}, weights queue ${C2_W_QUEUE:-1.0} kv ${C2_W_KV:-1.0}, new bonus ${C2_NEW_BONUS:-0.3} over ${C2_NEW_WINDOW_S:-120} s, hold ${C2_HOLD:-1} (used only by c2)"
echo "Max len:    ${MAX_MODEL_LEN} tokens"
echo "Time:       $TIMESTAMP_START"
echo "=========================================================="

ROUTER_PORT=$((15000 + RANDOM % 10000))
# This run's own registry folder and replica job name, so only its own replicas are seen and cancelled.
export REGISTRY="${RELAY_SCRATCH}/registry/${SLURM_JOB_ID}"
export RELAY_REPLICA_JOB_NAME="relay-vllm-${SLURM_JOB_ID}"
export ROUTER_URL="http://127.0.0.1:${ROUTER_PORT}"
mkdir -p "$REGISTRY"
rm -f "${REGISTRY}"/*

module load python/3.11 2>/dev/null || true

# 1. Start Router in background
if [ "$ROUTER_POLICY" = "rr" ]; then
  ROUTER_CMD=(hpc/router.py --routing rr)
else
  ROUTER_CMD=(hpc/router_jsq.py --policy "$ROUTER_POLICY")
fi
echo "[Control] Starting router (${ROUTER_CMD[*]}) on port $ROUTER_PORT..."
python3 -u "${ROUTER_CMD[@]}" --port "$ROUTER_PORT" --registry "$REGISTRY" > "logs/router-${SLURM_JOB_ID}.log" 2>&1 &
ROUTER_PID=$!

cleanup() {
  echo "[Control] Cleaning up background processes and replicas..."
  kill -9 "$ROUTER_PID" "${VLLM_PID:-}" 2>/dev/null || true
  kill -9 "${AUTOSCALER_PID:-}" 2>/dev/null || true
  scancel -u "$USER" -n "$RELAY_REPLICA_JOB_NAME" 2>/dev/null || true
  rm -rf "${REGISTRY}" 2>/dev/null || true
  echo "[Control] Cleanup complete."
}
trap cleanup EXIT

# 2. Start initial baseline replica (1 GPU)
submit_baseline() {
echo "[Control] Launching baseline vLLM replica locally on GPU node..."
VLLM_PORT=$((20000 + RANDOM % 20000))
export OUTLINES_CACHE_DIR="/tmp/outlines-${SLURM_JOB_ID}"
mkdir -p "$OUTLINES_CACHE_DIR"
module load singularity 2>/dev/null || module load apptainer 2>/dev/null || true
CONTAINER_CMD=$(command -v singularity || command -v apptainer)
$CONTAINER_CMD exec --nv --bind "/scratch/${NETID}" "$HPC_SIF" \
  vllm serve "$HPC_MODEL_DIR" --served-model-name "$MODEL_ID" \
  --host 0.0.0.0 --port "$VLLM_PORT" --max-model-len "$MAX_MODEL_LEN" \
  > "logs/vllm-${SLURM_JOB_ID}.out" 2>&1 &
VLLM_PID=$!
BASE_JOB="$SLURM_JOB_ID"
echo "$(hostname -s):${VLLM_PORT}" > "${REGISTRY}/${SLURM_JOB_ID}"
  BASE_HELD=0
  echo "Submitted batch job ${BASE_JOB}"
}

# Burst can fail to start a job on a GPU node that is still booting and then hold it
# ("user env retrieval failed requeued held"); a held job never starts on its own.
# First time: release it. If release is refused or it is held again: cancel it and submit a new one.
unhold_baseline() {
  local reason
  reason=$(squeue -h -j "$BASE_JOB" -o "%r" 2>/dev/null || true)
  echo "$reason" | grep -qi "held" || return 0
  BASE_HELD=$((BASE_HELD + 1))
  if [ "$BASE_HELD" -eq 1 ] && scontrol release "$BASE_JOB" 2>/dev/null; then
    echo "[Control] Baseline replica ${BASE_JOB} was held (${reason}); released it"
  else
    echo "[Control] Baseline replica ${BASE_JOB} is held (${reason}); cancelling it and submitting a new one"
    scancel "$BASE_JOB" 2>/dev/null || true
    submit_baseline
  fi
}

echo "[Control] Submitting initial baseline replica..."
submit_baseline

# Wait for 1 healthy replica in router, at most BASELINE_TIMEOUT_S
BASELINE_TIMEOUT_S="${BASELINE_TIMEOUT_S:-2400}"
echo "[Control] Waiting up to ${BASELINE_TIMEOUT_S} s for 1 replica to be healthy in router..."
WAIT_START=$(date +%s)
while true; do
  unhold_baseline
  STATUS=$(curl -s "http://127.0.0.1:${ROUTER_PORT}/router/status" || echo '{"count": 0}')
  COUNT=$(echo "$STATUS" | python3 -c "import sys, json; print(json.load(sys.stdin).get('count', 0))" 2>/dev/null || echo 0)
  if [ "$COUNT" -ge 1 ]; then
    echo "[Control] 1 replica is healthy and registered after $(( $(date +%s) - WAIT_START )) s"
    break
  fi
  if [ $(( $(date +%s) - WAIT_START )) -ge "$BASELINE_TIMEOUT_S" ]; then
    echo "[Control] No healthy replica after ${BASELINE_TIMEOUT_S} s; marking the run FAILED" >&2
    echo "baseline replica not healthy after ${BASELINE_TIMEOUT_S} s" > "${RESULTS_DIR}/FAILED"
    exit 1
  fi
  sleep 5
done

# 3. Start Autoscaler in background
echo "[Control] Starting autoscaler for Strategy $STRATEGY..."
AUTOSCALER_ARGS=(--strategy "$AUTOSCALER_STRATEGY" --results-dir "$RESULTS_DIR" --cold-start-s "$COLD_START_S")
if [ -n "$THRESHOLD" ]; then
  AUTOSCALER_ARGS+=(--threshold "$THRESHOLD")
fi
python3 -u hpc/autoscaler.py "${AUTOSCALER_ARGS[@]}" > "logs/autoscaler-${SLURM_JOB_ID}.log" 2>&1 &
AUTOSCALER_PID=$!

# 4. Run Load Test (trace replay or Locust)
echo "[Control] Launching load generator with pattern: $PATTERN..."
export RESULTS_DIR="$RESULTS_DIR"
export SHAPE="$PATTERN"
export MODEL_ID="$MODEL_ID"

if [[ "$PATTERN" == sharegpt* || "$PATTERN" == azure_* ]]; then
  python3 -u loadtest/replay_azure.py \
    --trace "$PATTERN" \
    --host "http://127.0.0.1:${ROUTER_PORT}" \
    --model-id "$MODEL_ID" \
    --max-len "$MAX_MODEL_LEN" \
    --results-dir "$RESULTS_DIR"
else
  locust -f loadtest/locustfile.py \
    --headless \
    --host "http://127.0.0.1:${ROUTER_PORT}" \
    --run-time 12m \
    --csv "${RESULTS_DIR}/locust" \
    --only-summary
fi

echo "[Control] Load generator finished. Waiting 30s stabilization window..."
sleep 30

TIMESTAMP_END=$(date -Is)

# Write meta.json with every setting that shapes the run
STUDY="$STUDY" STRATEGY="$STRATEGY" AUTOSCALER_STRATEGY="$AUTOSCALER_STRATEGY" PATTERN="$PATTERN" \
REPEAT="$REPEAT" THRESHOLD="$THRESHOLD" VARIANT="$VARIANT" TIMESTAMP_START="$TIMESTAMP_START" \
TIMESTAMP_END="$TIMESTAMP_END" COMMIT_HASH="$COMMIT_HASH" python3 - <<'EOF'
import json, os
e = os.environ
keys = ["MODEL_ID", "MAX_MODEL_LEN", "VLLM_TAG", "MIN_REPLICAS", "MAX_REPLICAS", "CHECK_INTERVAL_S",
        "SCALE_DOWN_WINDOW_S", "CPU_TARGET_PERCENT", "QUEUE_THRESHOLD", "TAP_SATURATION_THRESHOLD",
        "TAP_EWMA_ALPHA", "COLD_START_S", "ROUTER_POLICY", "ROUTER_CANCEL_ON_DISCONNECT", "SLO_TTFT_S",
        "C2_SLOTS", "C2_W_QUEUE", "C2_W_KV", "C2_NEW_BONUS", "C2_NEW_WINDOW_S", "C2_HOLD", "C2_QUEUE_TIMEOUT_S",
        "SLURM_JOB_ID"]
meta = {
    "platform": "nyu_hpc_burst",
    "study": e["STUDY"],
    "strategy": e["AUTOSCALER_STRATEGY"],
    "strategy_label": e["STRATEGY"],
    "pattern": e["PATTERN"],
    "repeat": int(e["REPEAT"]),
    "threshold": e["THRESHOLD"],
    "variant": e["VARIANT"],
    "model_id": e.get("MODEL_ID", ""),
    "start_time": e["TIMESTAMP_START"],
    "end_time": e["TIMESTAMP_END"],
    "git_commit": e["COMMIT_HASH"],
    "settings": {k: e.get(k, "") for k in keys},
}
with open(os.path.join(e["RESULTS_DIR"], "meta.json"), "w") as f:
    json.dump(meta, f, indent=2)
EOF

# Stop Autoscaler cleanly so it writes timeseries.csv and events.json
if [ -n "${AUTOSCALER_PID:-}" ]; then
  echo "[Control] Stopping autoscaler and writing timeseries..."
  kill -INT "$AUTOSCALER_PID" 2>/dev/null || true
  wait "$AUTOSCALER_PID" 2>/dev/null || true
fi

echo "=========================================================="
echo "Run Complete! Results saved to $RESULTS_DIR"
echo "=========================================================="
