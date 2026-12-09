#!/bin/bash
# Control Job on CPU partition for Relay HPC Experiments.
# Runs router.py, autoscaler.py, and Locust together.
#
# Usage:
#   sbatch --account=csci_ga_3033_085-2026fa hpc/control.sbatch <study> <strategy> <pattern> <repeat> [threshold]
# Example:
#   sbatch --account=csci_ga_3033_085-2026fa hpc/control.sbatch main b spike 1
#
#SBATCH --job-name=relay-ctrl
#SBATCH --account=csci_ga_3033_085-2026fa
#SBATCH --partition=n2c48m24
#SBATCH --cpus-per-task=2
#SBATCH --mem=16GB
#SBATCH --time=01:30:00
#SBATCH --output=logs/control-%j.out

set -euo pipefail
source config/relay.env

# Activate venv if present
if [ -f "/scratch/${NETID}/relay_env/bin/activate" ]; then
  source "/scratch/${NETID}/relay_env/bin/activate"
fi

STUDY="${1:-main}"
STRATEGY="${2:-b}"
PATTERN="${3:-spike}"
REPEAT="${4:-1}"
THRESHOLD="${5:-}"
ROUTING="${ROUTING:-rr}"   # router mode: rr (round robin) or jsq (join the shortest queue); set with ROUTING=jsq sbatch ...

TIMESTAMP_START=$(date -Is)
COMMIT_HASH=$(git rev-parse HEAD 2>/dev/null || echo "unknown")

RESULTS_DIR="results/hpc/${STUDY}/${STRATEGY}_${PATTERN}_r${REPEAT}"
if [ -n "$THRESHOLD" ]; then
  RESULTS_DIR="${RESULTS_DIR}_t${THRESHOLD}"
fi
if [ "$ROUTING" != "rr" ]; then
  RESULTS_DIR="${RESULTS_DIR}_${ROUTING}"
fi
mkdir -p "$RESULTS_DIR" logs

echo "=========================================================="
echo "Starting Relay HPC Experiment Run"
echo "Study:     $STUDY"
echo "Strategy:  $STRATEGY"
echo "Pattern:   $PATTERN"
echo "Repeat:    $REPEAT"
echo "Results:   $RESULTS_DIR"
echo "Time:      $TIMESTAMP_START"
echo "=========================================================="

ROUTER_PORT=$((15000 + RANDOM % 10000))
REGISTRY="${RELAY_SCRATCH}/registry"
mkdir -p "$REGISTRY"
# Runs submitted as a chain start right after the previous one: wait until its replicas are gone,
# then empty the registry so the router never sees a replica from the previous run.
for _ in $(seq 1 60); do
  squeue -h -u "$USER" -n relay-vllm 2>/dev/null | grep -q . || break
  echo "[Control] Waiting for replicas of the previous run to stop..."; sleep 5
done
find "$REGISTRY" -mindepth 1 -maxdepth 1 -type f -delete

# Ensure environment has locust, aiohttp, requests
module load python/3.11 2>/dev/null || true

# 1. Start Router in background
echo "[Control] Starting router on port $ROUTER_PORT..."
python3 hpc/router.py --port "$ROUTER_PORT" --registry "$REGISTRY" --routing "$ROUTING" > "logs/router-${SLURM_JOB_ID}.log" 2>&1 &
ROUTER_PID=$!

# Cleanup trap
cleanup() {
  echo "[Control] Cleaning up background processes and replicas..."
  kill -9 "$ROUTER_PID" 2>/dev/null || true
  kill -9 "${AUTOSCALER_PID:-}" 2>/dev/null || true
  scancel -u "$USER" -n relay-vllm 2>/dev/null || true   # pool replicas (relay-pool) are left running
  find "$REGISTRY" -mindepth 1 -maxdepth 1 -type f -delete 2>/dev/null || true
  echo "[Control] Cleanup complete."
}
trap cleanup EXIT

# 2. Start initial baseline replica (1 GPU). With POOL=1 (set by hpc/pool.sbatch) take a loaded one from the
#    warm pool instead; the cleanup below then hands every replica of this run back to the pool.
if [ "${POOL:-0}" = "1" ]; then
  echo "[Control] Taking the first replica from the warm pool..."
  until FIRST=$(python3 hpc/pool.py take); do
    echo "[Control] No free pool replica yet..."; sleep 10
  done
  echo "[Control] Using pool replica $FIRST"
else
  echo "[Control] Submitting initial baseline replica..."
  sbatch --export=ALL hpc/vllm_replica.sbatch
fi

# Wait for 1 healthy replica in router
echo "[Control] Waiting for 1 replica to be healthy in router..."
while true; do
  STATUS=$(curl -s "http://127.0.0.1:${ROUTER_PORT}/router/status" || echo '{"count": 0}')
  COUNT=$(echo "$STATUS" | python3 -c "import sys, json; print(json.load(sys.stdin).get('count', 0))" 2>/dev/null || echo 0)
  if [ "$COUNT" -ge 1 ]; then
    echo "[Control] 1 replica is healthy and registered!"
    break
  fi
  sleep 5
done

# 3. Start Autoscaler in background
echo "[Control] Starting autoscaler for Strategy $STRATEGY..."
AUTOSCALER_ARGS="--strategy $STRATEGY --results-dir $RESULTS_DIR"
if [ -n "$THRESHOLD" ]; then
  AUTOSCALER_ARGS="$AUTOSCALER_ARGS --threshold $THRESHOLD"
fi
python3 -u hpc/autoscaler.py $AUTOSCALER_ARGS > "logs/autoscaler-${SLURM_JOB_ID}.log" 2>&1 &
AUTOSCALER_PID=$!

# 4. Run Load Test (Azure Trace Replay or Locust)
echo "[Control] Launching load generator with pattern: $PATTERN..."
export RESULTS_DIR="$RESULTS_DIR"
export SHAPE="$PATTERN"
export MODEL_ID="$MODEL_ID"

if [ "$PATTERN" == "azure_conv" ] || [ "$PATTERN" == "azure_code" ] || [ "$PATTERN" == "sharegpt" ]; then
  python3 -u loadtest/replay_azure.py \
    --trace "$PATTERN" \
    --host "http://127.0.0.1:${ROUTER_PORT}" \
    --model-id "$MODEL_ID" \
    --results-dir "$RESULTS_DIR"
else
  locust -f loadtest/locustfile.py \
    --headless \
    --host "http://127.0.0.1:${ROUTER_PORT}" \
    --run-time 12m \
    --csv "${RESULTS_DIR}/locust" \
    --only-summary
fi

echo "[Control] Locust finished. Waiting 30s stabilization window..."
sleep 30

TIMESTAMP_END=$(date -Is)

# Write meta.json first
python3 -c "
import json
meta = {
    'platform': 'nyu_hpc_burst',
    'study': '${STUDY}',
    'strategy': '${STRATEGY}',
    'pattern': '${PATTERN}',
    'repeat': int('${REPEAT}'),
    'threshold': '${THRESHOLD}',
    'routing': '${ROUTING}',
    'pool': '${POOL:-0}' == '1',
    'variant': '' if '${ROUTING}' == 'rr' else '${ROUTING}',
    'model_id': '${MODEL_ID}',
    'start_time': '${TIMESTAMP_START}',
    'end_time': '${TIMESTAMP_END}',
    'git_commit': '${COMMIT_HASH}'
}
with open('${RESULTS_DIR}/meta.json', 'w') as f:
    json.dump(meta, f, indent=2)
"

# Stop Autoscaler cleanly so it writes timeseries.csv and events.json
if [ -n "${AUTOSCALER_PID:-}" ]; then
  echo "[Control] Stopping autoscaler and writing timeseries..."
  kill -INT "$AUTOSCALER_PID" 2>/dev/null || true
  wait "$AUTOSCALER_PID" 2>/dev/null || true
fi

echo "=========================================================="
echo "Run Complete! Results saved to $RESULTS_DIR"
echo "=========================================================="
